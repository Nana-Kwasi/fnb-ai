"""Telling the people on a desk that somebody is waiting for them.

A case on a queue is only useful to an agent who is looking at the queue. Outside working hours,
or on a quiet afternoon with the console closed, a customer can be handed to "a human" and sit
there while the row nobody is watching gets older. The inbox is the record; this is the nudge.

Three decisions worth stating:

**Everyone on the desk, not the most senior person on it.** The fraud-incident email picks one
owner and copies the rest, because a fraud case needs somebody accountable for it. This is the
opposite problem: a customer is waiting and whoever is at a screen should see it, so every active
member of the desk is addressed. Platform-scoped roles are excluded — an owner administers the
platform and is not staff at this bank.

**Sent after the case exists, never before.** The email says a case is waiting; if the row failed
to write there is nothing to wait for, and an agent opening a reference that does not resolve
trusts the next email less.

**Sent in the background, on its own database session.** A handoff is a conversational turn the
customer is watching; making them wait three seconds on an SMTP round trip to a mail server is
paying for the agent's convenience with the customer's time. The task takes nothing from the
caller's session, because that session is closed by the time it runs.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.care_escalation import CareEscalation, PRIORITY_HIGH, QUEUE_FRAUD
from app.models.platform_user import PlatformUser, PlatformUserTenant
from app.models.tenant import TenantBank
from app.observability import get_logger

logger = get_logger(__name__)

#: Who works which desk. Bank-scoped roles only: `owner` and `editor` are platform
#: administrators and have no business being paged about one bank's queue.
_DESK_ROLES = {
    "care": ("care_agent", "care_manager", "bank_admin"),
    QUEUE_FRAUD: ("fraud_analyst", "fraud_manager", "bank_admin"),
}

#: Addressed per case. Beyond this the mail is a mailing list rather than a notification, and
#: the size of the desk is a sign the bank wants a rota, not more copies.
_MAX_RECIPIENTS = 12


@dataclass(frozen=True)
class Recipient:
    email: str
    name: str
    role: str


async def desk_for_queue(db: AsyncSession, tenant_id, queue: str) -> list[Recipient]:
    """Every active person at this bank who can work this queue."""
    roles = _DESK_ROLES.get((queue or "care").lower(), _DESK_ROLES["care"])
    rows = (
        await db.execute(
            select(PlatformUser)
            .join(PlatformUserTenant, PlatformUserTenant.user_id == PlatformUser.id)
            .where(
                PlatformUserTenant.tenant_id == tenant_id,
                PlatformUser.is_active.is_(True),
                PlatformUser.role.in_(list(roles)),
            )
        )
    ).scalars().all()
    people = [
        Recipient(
            email=u.email,
            name=u.display_name or u.email.split("@")[0],
            role=u.role,
        )
        for u in rows
        if (u.email or "").strip()
    ]
    people.sort(key=lambda r: (r.role, r.email))
    return people[:_MAX_RECIPIENTS]


def _from_fraud_engine(row: CareEscalation) -> bool:
    """Raised by the fraud engine on a payment, not by a customer asking for a person."""
    return (row.channel or "") == "fraud_engine"


def _subject(row: CareEscalation, bank_name: str) -> str:
    desk = "Fraud" if row.queue == QUEUE_FRAUD else "Customer care"
    urgency = "URGENT " if row.priority == PRIORITY_HIGH else ""
    if _from_fraud_engine(row):
        held = "held" in (row.trigger_message or "")
        what = "payment held, waiting for the customer" if held else "payment stopped"
        return f"[{urgency}{desk}] {row.reference_code} — {what}"
    return f"[{urgency}{desk}] {row.reference_code} — a customer is waiting"


#: Chip labels and bare confirmations. They are what the customer *tapped*, not what they wanted.
_NOT_A_QUESTION = {
    "raise a new case", "talk to agent", "talk to a human agent", "talk to an agent",
    "yes", "no", "ok", "okay", "yes please", "put me through", "yes put me through",
    "agent", "human", "human agent", "follow up", "sure", "thanks", "thank you",
}


def _is_a_question(text: str) -> bool:
    """Whether this is something the customer wanted, rather than how they asked to be passed on.

    "Talk to a human agent" is a request for a person, not a question for one — and there are a
    dozen phrasings of it. The engine already owns that definition for routing, so it is asked
    rather than re-listed here; two lists of the same phrases drift, and the one that drifts is
    always the copy.
    """
    t = " ".join(str(text or "").lower().split())
    if not t or t in _NOT_A_QUESTION:
        return False
    try:
        from app.services.care_engine import _wants_human_agent

        if _wants_human_agent(t):
            return False
    except Exception:  # noqa: BLE001 — imported late to avoid a cycle; absence is not fatal
        pass
    return True


def _what_they_wanted(row: CareEscalation) -> str:
    """The customer's own question, not the button that got them here.

    ``trigger_message`` is the message that caused the handoff, and on the commonest path that
    is a chip: an agent opened the email and read *What they said: "Raise a new case"*, which
    tells them nothing and is the exact re-explaining this notice exists to prevent. The
    transcript has the real question a turn or two earlier.
    """
    trigger = (row.trigger_message or "").strip()
    if _is_a_question(trigger):
        return trigger

    for entry in reversed(list(row.transcript or [])):
        if not isinstance(entry, dict) or entry.get("role") != "user":
            continue
        text = str(entry.get("content") or "").strip()
        if _is_a_question(text):
            return text
    return trigger or "(no message recorded)"


def _plain_fraud_engine(row: CareEscalation, console_url: str | None) -> str:
    """A case the fraud engine opened on a payment. Nobody "said" anything, so don't pretend."""
    tx = (row.context or {}).get("transaction") or {}
    reasons = [str(r) for r in (tx.get("reasons") or []) if r]
    held = "held" in (row.trigger_message or "")
    lines = [
        "Our fraud checks held a payment and the customer has been asked to confirm it."
        if held else "Our fraud checks stopped a payment.",
        "",
        f"Reference:   {row.reference_code}",
        f"Priority:    {row.priority}",
        f"Customer:    {row.customer_external_id or 'not identified'}",
        f"Payment:     {tx.get('id') or 'unknown'}",
        f"Amount:      {tx.get('amount') or '?'} {tx.get('currency') or ''}".rstrip(),
        f"Decision:    {tx.get('decision') or '?'}",
    ]
    if tx.get("risk_score") is not None:
        lines.append(f"Risk score:  {tx.get('risk_score')}")
    if reasons:
        lines += ["", "Why it was flagged:"] + [f"  - {r}" for r in reasons[:6]]
    lines.append("")
    if held:
        lines += [
            "If the customer confirms it was them, the payment is sent and this case closes "
            "itself. If they say it wasn't, the card is frozen and the case stays open for you.",
            "",
        ]
    if console_url:
        lines += [f"Open the case: {console_url}", ""]
    return "\n".join(lines).rstrip()


def _plain(row: CareEscalation, bank_name: str, console_url: str | None) -> str:
    if _from_fraud_engine(row):
        return _plain_fraud_engine(row, console_url)
    desk = "fraud team" if row.queue == QUEUE_FRAUD else "customer care team"
    asked = _what_they_wanted(row)
    lines = [
        f"A customer has been handed to the {desk} and is waiting.",
        "",
        f"Reference:   {row.reference_code}",
        f"Priority:    {row.priority}",
        f"Customer:    {row.customer_external_id or 'not identified'}",
        f"Channel:     {row.channel or 'chat'}",
        "",
        "What they said:",
        f'  "{asked[:400]}"',
        "",
    ]
    if console_url:
        lines += [f"Open the case: {console_url}", ""]
    lines += [
        f"This was raised automatically by the {bank_name} assistant when it could not help "
        "further. The conversation is attached to the case, so there is no need to ask the "
        "customer to explain it again.",
    ]
    return "\n".join(lines)


async def notify_desk(db: AsyncSession, bank: TenantBank, row: CareEscalation) -> None:
    """Email the desk that a case is waiting. Never raises, never blocks the caller.

    Everything that needs the caller's session is read here; the send itself is handed to a
    background task with only plain values, so it cannot touch a session that has been closed.
    """
    try:
        people = await desk_for_queue(db, bank.id, row.queue)
    except Exception:  # noqa: BLE001
        logger.warning("agent_notify_lookup_failed", exc_info=True)
        return

    if not people:
        # A real finding, not a quiet no-op: this bank has nobody who can work the queue its
        # own assistant is putting customers on.
        logger.warning(
            "agent_notify_no_desk",
            tenant_id=str(bank.id), queue=row.queue, reference=row.reference_code,
        )
        return

    base = (getattr(bank, "console_base_url", None) or "").rstrip("/")
    console_url = f"{base}/agent-inbox?ref={row.reference_code}" if base else None

    payload = {
        "tenant_id": str(bank.id),
        "bank_name": bank.name,
        "reference": row.reference_code,
        "subject": _subject(row, bank.name),
        "body": _plain(row, bank.name, console_url),
        "addresses": [p.email for p in people],
        "primary_name": people[0].name,
    }
    try:
        asyncio.get_running_loop().create_task(_send(payload))
    except RuntimeError:
        # No loop (a script, a test). Sending inline is fine there.
        await _send(payload)


async def _send(payload: dict) -> None:
    """Deliver the notice on a session of its own."""
    from app.database import AsyncSessionLocal
    from app.models.action_connector import CAPABILITY_EMAIL_SEND, MODE_DISABLED, MODE_LIVE
    from app.services import bank_connector, card_service
    from sqlalchemy import text as sa_text

    reference = payload["reference"]
    try:
        async with AsyncSessionLocal() as db:
            # set_config, not SET: Postgres does not accept a bind parameter in a SET
            # statement, and interpolating the id into the SQL to work around that is how a
            # tenant id becomes an injection point. The third argument scopes it to the
            # transaction, which is what SET LOCAL would have done.
            await db.execute(
                sa_text("SELECT set_config('app.tenant_id', :t, true)"),
                {"t": payload["tenant_id"]},
            )
            connector = await card_service.get_connector(
                db, payload["tenant_id"], CAPABILITY_EMAIL_SEND
            )
            if connector is None or connector.mode != MODE_LIVE:
                mode = connector.mode if connector is not None else "not configured"
                logger.info(
                    "agent_notify_not_sent", reference=reference, email_mode=mode,
                    to=payload["addresses"],
                )
                return
            if connector.mode == MODE_DISABLED:
                return

            primary, *copies = payload["addresses"]
            call = await bank_connector.execute(
                connector,
                {
                    "to_email": primary,
                    "to_name": payload["primary_name"],
                    "cc": ", ".join(copies),
                    "subject": payload["subject"],
                    "body": payload["body"],
                    "html": "",
                    "reference": reference,
                    "bank_name": payload["bank_name"],
                },
                idempotency_key=f"desk-{reference}",
            )
        if getattr(call, "ok", False):
            logger.info(
                "agent_notify_sent", reference=reference, to=payload["addresses"],
            )
        else:
            logger.warning(
                "agent_notify_failed", reference=reference,
                detail=(getattr(call, "detail", "") or "")[:200],
            )
    except Exception:  # noqa: BLE001 — a notification must never surface to the customer
        logger.warning("agent_notify_error", reference=reference, exc_info=True)
