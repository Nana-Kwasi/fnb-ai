"""Creating a human handoff, and telling the customer only what actually happened.

The rule this module exists to enforce: the assistant may promise a human only when a human can
in fact be reached. Previously it always said "someone will be with you shortly" — with no queue,
no record and no one notified — which is a false statement made to a customer at the moment they
have given up on the bot, and often while reporting fraud.

So the reply is composed from the outcome, not from a template. A tenant with an agent inbox is
told their request is waiting and given a reference. A tenant with nowhere to route is given the
bank's published phone and email and promised nothing at all. Both are true.
"""
from __future__ import annotations

import logging
import secrets
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from typing import Any, Dict, List

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AuditLog, Customer, TenantBank
from app.models.care_escalation import (
    ESCALATION_QUEUES,
    MODE_CONTACT_ONLY,
    MODE_LIVE,
    MODE_QUEUE,
    PRIORITY_HIGH,
    PRIORITY_NORMAL,
    QUEUE_CARE,
    QUEUE_FRAUD,
    STATUS_OPEN,
    CareEscalation,
)

logger = logging.getLogger(__name__)

# Ambiguous characters are left out: this code is read aloud down a phone line and typed back by
# someone who is already annoyed. No O/0, I/1, or the letter S next to 5.
_CODE_ALPHABET = "ABCDEFGHJKLMNPQRTUVWXYZ2346789"
_CODE_LENGTH = 5
_CODE_ATTEMPTS = 6

# How many turns of the conversation travel with the escalation. Enough for an agent to see what
# was being discussed and what the assistant already tried, without shipping a whole session.
_TRANSCRIPT_TURNS = 12
_TRANSCRIPT_CHARS = 1200

# Intents where a person waiting is not a queue item but a possible live fraud. These jump the
# queue, because the cost of being slow here is money leaving the account.
_HIGH_PRIORITY_INTENTS = {
    # Someone asking to stop their whole account believes money is leaving it right now.
    "ACCOUNT_BLOCK",
    "FRAUD_REPORT",
    "FRAUD_HISTORY",
    "FRAUD_CASE_STATUS",
    "CARD_BLOCK",
    "CARD_ACTION",
    "DISPUTE",
    "TRANSACTION_DETAIL_LOOKUP",
}
_HIGH_PRIORITY_WORDS = (
    "fraud",
    "stolen",
    "hacked",
    "unauthorised",
    "unauthorized",
    "scam",
    "don't recognise",
    "do not recognise",
    "didn't make",
    "did not make",
)


def _bank_prefix(bank: TenantBank) -> str:
    """A short tenant tag for the reference code, so codes from two banks never look alike."""
    name = ((bank.tone_config or {}).get("bank_name") or bank.name or "BANK").upper()
    initials = "".join(word[0] for word in name.split() if word[:1].isalpha())
    tag = (initials or name)[:3]
    return "".join(ch for ch in tag if ch.isalnum()) or "BNK"


def _new_code(bank: TenantBank) -> str:
    body = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(_CODE_LENGTH))
    return f"{_bank_prefix(bank)}-{body}"


def resolve_mode(bank: TenantBank) -> str:
    """Where this bank's handoffs go.

    Defaults to ``contact_only``, and that default is the point: a bank that has not told us where
    its agents are does not have agents in our inbox, and saying otherwise would put us straight
    back to promising a human nobody has queued. Switching a tenant to ``queue`` is a deliberate
    statement that somebody is watching it.
    """
    configured = str((bank.tone_config or {}).get("escalation_mode") or "").strip().lower()
    if configured in (MODE_QUEUE, MODE_CONTACT_ONLY, MODE_LIVE):
        # live is reserved for the connector work; until that exists, treat it as contact_only
        # rather than claiming a forward that cannot happen.
        return MODE_CONTACT_ONLY if configured == MODE_LIVE else configured
    return MODE_CONTACT_ONLY


# How far back to look for what this escalation is actually about. An escalation is confirmed with
# "yes", and the intent on that turn is HUMAN_ESCALATION — so judging urgency from the triggering
# message alone rated a conversation that opened "did fraud happen on my account?" as NORMAL. The
# subject is a few turns up, which is exactly where the customer left it.
_PRIORITY_LOOKBACK_TURNS = 6


def _priority_for(
    reason_intent: str | None,
    message: str | None,
    history: List[Dict[str, str]] | None = None,
) -> str:
    if (reason_intent or "").upper() in _HIGH_PRIORITY_INTENTS:
        return PRIORITY_HIGH
    candidates = [(message or "")]
    # Only the customer's own turns. The assistant's replies quote fraud vocabulary constantly —
    # every flagged-transaction list says "fraud" — so including them would mark almost everything
    # urgent, and a priority that is always HIGH orders the queue no better than none at all.
    for turn in (history or [])[-_PRIORITY_LOOKBACK_TURNS:]:
        if (turn.get("role") or "") == "user":
            candidates.append(turn.get("content") or "")
    for text in candidates:
        low = text.lower()
        if any(word in low for word in _HIGH_PRIORITY_WORDS):
            return PRIORITY_HIGH
    return PRIORITY_NORMAL


def _support_contact(bank: TenantBank) -> Dict[str, str]:
    tc = bank.tone_config or {}
    out: Dict[str, str] = {}
    if tc.get("support_phone"):
        out["phone"] = str(tc["support_phone"])
    if tc.get("support_email"):
        out["email"] = str(tc["support_email"])
    return out


def _trim_transcript(history: List[Dict[str, str]] | None) -> List[Dict[str, str]]:
    turns = [
        {
            "role": str(t.get("role") or ""),
            "content": (t.get("content") or "")[:_TRANSCRIPT_CHARS],
        }
        for t in (history or [])
        if (t.get("content") or "").strip()
    ]
    return turns[-_TRANSCRIPT_TURNS:]


def _agent_context(profile: Dict[str, Any] | None) -> Dict[str, Any]:
    """The account facts an agent needs to open this cold.

    A deliberate subset. An escalation is read by a human being, so it carries what shortens the
    call — who they are, how long they have banked here, what the fraud engine has done to them
    recently — and not the whole profile, which would bury it.
    """
    p = profile or {}
    fraud = p.get("fraud") or {}
    cards = p.get("cards") or []
    return {
        "customer_external_id": p.get("customer_external_id"),
        "tenure": p.get("tenure"),
        "account_count": p.get("account_count"),
        "is_flagged": p.get("is_flagged"),
        "risk_band": p.get("risk_band"),
        "cards": [
            {"masked": c.get("masked"), "status": c.get("status"), "label": c.get("label")}
            for c in cards
            if isinstance(c, dict)
        ][:4],
        "fraud": {
            "blocked": fraud.get("blocked"),
            "otp_challenged": fraud.get("otp_challenged"),
            "confirmed_fraud": fraud.get("confirmed_fraud"),
            "open_alerts": fraud.get("open_alerts"),
        },
    }


async def create_escalation(
    db: AsyncSession,
    bank: TenantBank,
    *,
    session_id: str,
    chat_session_id: Any | None,
    customer: Customer | None,
    customer_external_id: str | None,
    reason_intent: str | None,
    trigger_message: str | None,
    channel: str | None,
    history: List[Dict[str, str]] | None,
    profile: Dict[str, Any] | None,
    queue: str = QUEUE_CARE,
    priority: str | None = None,
    #: Extra case detail (e.g. the payment a fraud hold is about), merged in before the desk is
    #: emailed so the notice can show it.
    extra_context: Dict[str, Any] | None = None,
) -> CareEscalation | None:
    """Record a handoff request. Returns the row, or None if it could not be written.

    None matters: the caller must then tell the customer the truth about that, rather than
    reporting a queue position that does not exist.
    """
    mode = resolve_mode(bank)
    row = CareEscalation(
        tenant_id=bank.id,
        reference_code=_new_code(bank),
        session_id=str(session_id),
        chat_session_id=chat_session_id,
        customer_external_id=customer_external_id or (customer.external_id if customer else None),
        customer_id=customer.id if customer is not None else None,
        status=STATUS_OPEN,
        # An explicit priority wins: an automatic fraud escalation already knows the payment was
        # blocked, which is stronger evidence than anything that can be inferred from the wording
        # of a chat message.
        priority=priority or _priority_for(reason_intent, trigger_message, history),
        mode=mode,
        queue=queue if queue in ESCALATION_QUEUES else QUEUE_CARE,
        reason_intent=(reason_intent or None),
        trigger_message=(trigger_message or None),
        channel=channel,
        transcript=_trim_transcript(history),
        context={**_agent_context(profile), **(extra_context or {})},
    )

    # The code is random, so a clash is rare but not impossible; retry rather than fail the turn.
    for attempt in range(_CODE_ATTEMPTS):
        try:
            db.add(row)
            await db.flush()
            break
        except IntegrityError:
            await db.rollback()
            if attempt == _CODE_ATTEMPTS - 1:
                logger.warning("care_escalation_code_collision_exhausted")
                return None
            row.reference_code = _new_code(bank)
        except SQLAlchemyError:
            logger.warning("care_escalation_write_failed", exc_info=True)
            return None

    db.add(
        AuditLog(
            tenant_id=bank.id,
            event_type="CARE_ESCALATION_CREATED",
            entity_type="care_escalation",
            entity_id=row.id,
            actor_type="customer",
            actor_id=row.customer_external_id,
            event_data={
                "channel": "care_chat",
                "reference_code": row.reference_code,
                "mode": row.mode,
                "priority": row.priority,
                "reason_intent": row.reason_intent,
                "session_id": row.session_id,
            },
        )
    )

    # Tell the desk somebody is waiting.
    #
    # Here rather than at the nine call sites, for the same reason the fraud check sits with the
    # debit: a notification that each caller has to remember is a notification that one of them
    # eventually will not. Every path that hands a customer to a human comes through this
    # function, so this is the only place that has to be right.
    #
    # After the row is flushed and the audit entry written, so the email never announces a case
    # that does not exist. It never raises and never blocks.
    try:
        from app.services import agent_notify

        await agent_notify.notify_desk(db, bank, row)
    except Exception:  # noqa: BLE001
        logger.warning("care_escalation_notify_failed", exc_info=True)

    return row


def escalation_reply(bank: TenantBank, row: CareEscalation | None) -> str:
    """What to tell the customer, derived from what actually happened.

    Three genuinely different outcomes, and the wording separates them because the customer's next
    move depends on which one they got: wait, call, or call *and* know we lost the request.
    """
    contact = _support_contact(bank)
    contact_line = ""
    if contact.get("phone") and contact.get("email"):
        contact_line = f"You can also reach us on {contact['phone']} or at {contact['email']}."
    elif contact.get("phone"):
        contact_line = f"You can also reach us on {contact['phone']}."
    elif contact.get("email"):
        contact_line = f"You can also reach us at {contact['email']}."
    else:
        contact_line = "You can also reach us on the number in the app under Help or Contact us."

    if row is None:
        # The write failed. Saying "someone will be with you shortly" here would be the exact
        # failure this module exists to remove, so it says so and points at a channel that works.
        return (
            "I couldn't log that request just now, so I don't want to tell you someone is coming "
            "when I can't be sure of it.\n\n" + contact_line
        )

    hours = str((bank.tone_config or {}).get("support_hours") or "").strip()
    hours_line = f" Our team is available {hours}." if hours else ""

    if row.mode == MODE_QUEUE and not agents_available(bank):
        # Queued, but nobody is there. Saying when they open is the whole point: "we'll get back to
        # you" with no time attached is what makes a customer send the same message six times.
        opens = next_open_phrase(bank)
        when = f" They open {opens}." if opens else ""
        hotline = urgent_contact(bank)
        urgent_line = ""
        if hotline:
            urgent_line = (
                f"\n\nIf this can't wait — money moving, a card you can't account for — call "
                f"{hotline} now; that line is answered around the clock."
            )
        elif row.priority == PRIORITY_HIGH:
            # No out-of-hours number published, and this looked urgent. Say what the customer can
            # do themselves rather than leave them holding it until morning.
            urgent_line = (
                "\n\nIf this can't wait, I can block your card right now — just ask, and it takes "
                "effect immediately."
            )
        return (
            f"Our customer care team is closed at the moment, so I won't pretend someone is about "
            f"to reply.{when} I've put this in their queue with our whole conversation attached, "
            f"so they'll have the background when they pick it up.\n\n"
            f"Your reference is **{row.reference_code}**.{urgent_line}\n\n"
            "I'm still here in the meantime — balances, transactions, blocking a card."
        )

    if row.mode == MODE_QUEUE:
        urgent = " I've marked it urgent." if row.priority == PRIORITY_HIGH else ""
        return (
            f"Done — I've passed this to our customer care team and they can see our whole "
            f"conversation, so you won't have to explain it again.{urgent}\n\n"
            f"Your reference is **{row.reference_code}** — quote it if you contact us in the "
            f"meantime.{hours_line}\n\n" + contact_line
        )

    # contact_only: no inbox, so no queue and no waiting. Say that plainly.
    return (
        "I've logged this so our team can see you asked for a person, but I can't put you "
        "through from here — I'd rather tell you that than leave you waiting on a callback "
        f"that isn't coming.\n\nYour reference is **{row.reference_code}**, and quoting it means "
        f"you won't have to start from the beginning.{hours_line}\n\n" + contact_line
    )


# ── Business hours ────────────────────────────────────────────────────────────────────────
# A queue is only a queue while somebody is at it. Without this, a bank whose agents work 8-to-5
# still had the assistant stand down at 2am, leaving the customer talking into a chat where nobody
# — not the agent, who is asleep, and not the bot, which had been told to be quiet — would answer
# until morning.
#
# Configured per tenant under ``tone_config.escalation_hours``:
#
#   {"timezone": "Africa/Accra",
#    "weekly": {"mon": ["08:00","17:00"], ..., "sat": ["09:00","13:00"], "sun": null},
#    "holidays": ["2026-12-25"]}
#
# Absent means always open, and that default is deliberate: switching a tenant to ``queue`` mode is
# already an explicit statement that somebody is watching, so hours are a narrowing of a promise
# that has been made, never the thing that creates it.
#
# A call centre that runs around the clock says so explicitly with ``{"always": true}``. That is the
# same behaviour as omitting the block, but it records the intent — otherwise "no hours configured"
# and "we staff every hour of every day" look identical in the config, and the next person to touch
# it cannot tell whether the schedule was decided or simply never filled in.
_DAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
# How far ahead to look for the next opening. Long enough to step over a holiday weekend without
# looping forever on a schedule that is closed every day — which is a misconfiguration, and is
# reported as "no opening found" rather than guessed at.
_NEXT_OPEN_HORIZON_DAYS = 14


def _hours_config(bank: TenantBank) -> Dict[str, Any] | None:
    """The schedule to enforce, or None when the queue is open around the clock."""
    cfg = (bank.tone_config or {}).get("escalation_hours")
    if not isinstance(cfg, dict):
        return None
    if cfg.get("always") is True:
        # Staffed 24/7. Returning None puts it on the same path as an unconfigured tenant, so
        # there is exactly one always-open branch rather than two that can drift apart.
        return None
    if not isinstance(cfg.get("weekly"), dict):
        return None
    return cfg


def _tenant_zone(bank: TenantBank, cfg: Dict[str, Any] | None) -> ZoneInfo:
    name = str((cfg or {}).get("timezone") or (bank.tone_config or {}).get("timezone") or "Africa/Accra")
    try:
        return ZoneInfo(name)
    except Exception:  # noqa: BLE001 - a bad timezone must not stop a customer being helped
        return ZoneInfo("Africa/Accra")


def _window_for(cfg: Dict[str, Any], local: datetime) -> tuple[time, time] | None:
    """Opening window for the local date, or None when closed that day."""
    if local.strftime("%Y-%m-%d") in {str(d) for d in (cfg.get("holidays") or [])}:
        return None
    raw = (cfg.get("weekly") or {}).get(_DAY_KEYS[local.weekday()])
    if not raw or not isinstance(raw, (list, tuple)) or len(raw) != 2:
        return None
    try:
        start_h, start_m = (int(x) for x in str(raw[0]).split(":"))
        end_h, end_m = (int(x) for x in str(raw[1]).split(":"))
        # "24:00" is how people write midnight-at-the-end-of-today, and it is not a valid `time`.
        # Left unhandled it raised ValueError, which this function reports as "closed" — so a bank
        # writing ["00:00","24:00"] to mean *always open* got a queue that was shut every hour of
        # every day. Clamped to the last minute of the day instead.
        if end_h >= 24:
            end_h, end_m = 23, 59
        return time(start_h, start_m), time(end_h, end_m)
    except (ValueError, TypeError):
        return None


def agents_available(bank: TenantBank, now: datetime | None = None) -> bool:
    """Is anyone at the queue right now?"""
    cfg = _hours_config(bank)
    if cfg is None:
        return True
    local = (now or datetime.now(timezone.utc)).astimezone(_tenant_zone(bank, cfg))
    window = _window_for(cfg, local)
    if window is None:
        return False
    start, end = window
    return start <= local.time() < end


def next_open_phrase(bank: TenantBank, now: datetime | None = None) -> str | None:
    """When the team next opens, phrased for a customer ("tomorrow at 08:00").

    Returned as words rather than a timestamp because it is read in a chat bubble, and a customer
    reading "Monday at 08:00" knows what to do with it where an ISO datetime is noise.
    """
    cfg = _hours_config(bank)
    if cfg is None:
        return None
    zone = _tenant_zone(bank, cfg)
    local = (now or datetime.now(timezone.utc)).astimezone(zone)

    for offset in range(_NEXT_OPEN_HORIZON_DAYS):
        day = local + timedelta(days=offset)
        window = _window_for(cfg, day)
        if window is None:
            continue
        start, _end = window
        # Today only counts if the opening is still ahead of us.
        if offset == 0 and local.time() >= start:
            continue
        opens = start.strftime("%H:%M")
        if offset == 0:
            return f"later today at {opens}"
        if offset == 1:
            return f"tomorrow at {opens}"
        return f"{day.strftime('%A')} at {opens}"
    return None


def urgent_contact(bank: TenantBank) -> str | None:
    """A number that is answered outside office hours, if the bank publishes one.

    Separate from ``support_phone`` on purpose: pointing someone reporting fraud at a line that
    rings out at 2am is worse than telling them the office is shut.
    """
    tc = bank.tone_config or {}
    value = tc.get("support_phone_24h") or tc.get("fraud_hotline")
    return str(value).strip() if value else None


# ── Handoff: the window where a person, not the bot, owns the conversation ────────────────
# Stored on the chat session so every entry point sees it, because the customer can be in the app,
# come back an hour later, or reconnect on another device, and in all three cases the bot must stay
# quiet. Kept in `metadata` rather than a new column: the escalation row is the record, this is
# just a pointer to it plus when it started.
_HANDOFF_KEY = "handoff"

# How long an unclaimed handoff waits before the customer is told plainly that nobody has picked it
# up. Silence is the thing that makes people give up on a queue, and a chat window gives no other
# clue that anything is happening.
UNCLAIMED_WARNING_MINUTES = 10


def start_handoff(session: Any, row: CareEscalation, bank: TenantBank) -> None:
    """Hand the conversation to a person. Only meaningful when there is a person to hand it to."""
    if row is None or row.mode != MODE_QUEUE:
        # contact_only has no queue behind it, so standing the bot down would leave the customer
        # talking to nobody at all — strictly worse than a bot that keeps trying to help.
        return
    if not agents_available(bank):
        # Out of hours. The case is still queued for the morning, but the assistant keeps the
        # conversation: it is the only thing that can help tonight, and going quiet until 8am is
        # the worst of both — no agent, and no bot either.
        return
    ctx = dict(session.metadata_ or {})
    ctx[_HANDOFF_KEY] = {
        "escalation_id": str(row.id),
        "reference_code": row.reference_code,
        "since": datetime.now(timezone.utc).isoformat(),
    }
    session.metadata_ = ctx
    session.escalated = True


def handoff_state(session: Any) -> Dict[str, Any] | None:
    state = (session.metadata_ or {}).get(_HANDOFF_KEY)
    return state if isinstance(state, dict) and state.get("escalation_id") else None


def end_handoff(session: Any) -> None:
    """Give the conversation back to the assistant."""
    ctx = dict(session.metadata_ or {})
    ctx.pop(_HANDOFF_KEY, None)
    session.metadata_ = ctx
    session.escalated = False


# The customer's way out. Someone who has been waiting and changes their mind must not have to wait
# for an agent in order to stop waiting for an agent.
_LEAVE_HANDOFF_SHAPES = (
    "never mind",
    "nevermind",
    "cancel that",
    "cancel the request",
    "forget it",
    "no longer need",
    "dont need an agent",
    "do not need an agent",
    "back to the bot",
    "talk to the bot",
    "cancel my request",
    # Closing the case is a request addressed to the assistant, not to the agent handling it.
    # Without these it was swallowed by the silent handoff and the customer got no reply at all
    # to "can you close that ticket for me?" — a question only the assistant can act on.
    "close that ticket",
    "close this ticket",
    "close my ticket",
    "close the ticket",
    "close that case",
    "close this case",
    "close my case",
    "close the case",
    "withdraw my complaint",
    "withdraw the case",
)


def wants_to_leave_handoff(message: str) -> bool:
    t = " ".join((message or "").lower().replace("'", "").split())
    return any(s in t for s in _LEAVE_HANDOFF_SHAPES)


def handoff_receipt(row: CareEscalation | None, bank: TenantBank, waited_minutes: int) -> str:
    """What the assistant says while a human owns the conversation.

    It says something rather than nothing, because a message that appears to vanish is why people
    send it four times. But it never answers the question — that is the agent's to answer now — and
    once the wait passes UNCLAIMED_WARNING_MINUTES with nobody assigned it stops implying that
    someone is mid-reply and gives them the phone number instead.
    """
    reference = row.reference_code if row is not None else None
    ref_part = f" (**{reference}**)" if reference else ""
    if row is not None and row.assigned_to:
        _name = (row.assigned_to or "").split("@")[0] if "@" in (row.assigned_to or "") else None
        if _name:
            return f"Sent to {_name}, who is on your case{ref_part}."
        return f"Sent to the agent on your case{ref_part}."
    if waited_minutes >= UNCLAIMED_WARNING_MINUTES:
        contact = _support_contact(bank)
        where = contact.get("phone") or contact.get("email")
        tail = f" If you'd rather not wait, call us on {where}." if where else ""
        return (
            f"Added to your case{ref_part}. Nobody has picked it up yet — I won't pretend "
            f"otherwise.{tail} Say **never mind** and I'll take it from here instead."
        )
    return (
        f"Added to your case{ref_part} — an agent will see it. "
        "Say **never mind** if you'd rather I carried on helping."
    )


async def find_by_reference(
    db: AsyncSession, bank: TenantBank, reference_code: str
) -> CareEscalation | None:
    """Look up an escalation the customer quotes back, so "any news on FNB-4K2Q7?" can be answered."""
    code = (reference_code or "").strip().upper()
    if not code:
        return None
    return (
        await db.execute(
            select(CareEscalation).where(
                CareEscalation.tenant_id == bank.id,
                CareEscalation.reference_code == code,
            )
        )
    ).scalars().first()


async def open_escalations_for_session(
    db: AsyncSession, bank: TenantBank, session_id: str
) -> List[CareEscalation]:
    """Still-open handoffs raised in this chat, so the assistant does not queue the same thing twice."""
    return list(
        (
            await db.execute(
                select(CareEscalation)
                .where(
                    CareEscalation.tenant_id == bank.id,
                    CareEscalation.session_id == str(session_id),
                    CareEscalation.status.in_((STATUS_OPEN, "ASSIGNED")),
                )
                .order_by(CareEscalation.created_at.desc())
            )
        )
        .scalars()
        .all()
    )


def touch(row: CareEscalation) -> None:
    row.updated_at = datetime.now(timezone.utc)


async def open_escalations_for_customer(
    db: AsyncSession, bank: TenantBank, customer_external_id: str, *, queue: str | None = None
) -> List[CareEscalation]:
    """Every still-open case this customer has, newest first — across all their chat sessions.

    Session-scoped lookup was not enough. A customer who opened a case on Tuesday and comes back
    on Thursday arrives in a new session, so the old case was invisible: the assistant either
    queued a duplicate or, worse, refused on the strength of whichever single case happened to
    be attached to the session it could see. What a person means by "my cases" is all of them.
    """
    conds = [
        CareEscalation.tenant_id == bank.id,
        CareEscalation.customer_external_id == str(customer_external_id),
        CareEscalation.status.in_((STATUS_OPEN, "ASSIGNED")),
    ]
    if queue:
        conds.append(CareEscalation.queue == queue)
    return list(
        (
            await db.execute(
                select(CareEscalation).where(*conds).order_by(CareEscalation.created_at.desc())
            )
        )
        .scalars()
        .all()
    )


def describe_case(row: CareEscalation) -> str:
    """One line a customer can recognise: reference, what it was about, when it was raised."""
    when = row.created_at.strftime("%d %b") if row.created_at else "recently"
    subject = (row.trigger_message or "").strip()
    if len(subject) > 60:
        subject = subject[:57].rstrip() + "…"
    desk = "fraud team" if row.queue == QUEUE_FRAUD else "customer care"
    bits = [f"**{row.reference_code}**", f"with {desk}", f"raised {when}"]
    line = " · ".join(bits)
    return f"{line}\n   “{subject}”" if subject else line


async def close_escalation(
    db: AsyncSession, row: CareEscalation, *, by_customer: bool = True
) -> None:
    """Withdraw a case at the customer's request.

    Marked resolved rather than deleted: the agent inbox should show that it was closed and by
    whom, not silently lose a row someone may already have started reading.
    """
    row.status = "RESOLVED"
    row.resolution_note = "Closed at the customer's request." if by_customer else "Closed."
    touch(row)
    await db.flush()


