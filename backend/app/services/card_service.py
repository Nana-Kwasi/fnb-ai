"""The one place a card's status is changed, whoever ends up doing the work.

``care_actions`` decides *whether* to act — it gets consent, names the card, states the
consequences. This module decides *who* acts:

  * a bank with a ``live`` connector configured → the instruction goes to the bank's API and
    the local row is updated only after the bank confirms;
  * a bank with no connector, or ``mirror`` mode → the local row is the system of record,
    which is how the demo and development environments run;
  * ``disabled`` → the platform refuses, and the assistant offers a human instead.

Why the seam is here rather than inside ``care_actions``: the consent rules must hold
identically whichever backend performs the action, and the reply the customer sees must
depend on whether the card really changed. Putting the branch in one function with one
return type is what makes both of those checkable.

Reads deliberately do **not** go through the bank on the chat hot path. Every care turn
builds a customer profile, and putting a third-party HTTP call in that path would make an
outage at the bank look like an outage in the assistant. The local table is the read model;
``sync_cards_from_bank`` refreshes it from the bank's ``cards.list`` endpoint on demand.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AuditLog, Customer, CustomerCard, TenantActionConnector, TenantBank
from app.models.action_connector import (
    CAPABILITY_CARD_BLOCK,
    CAPABILITY_CARD_LIST,
    CAPABILITY_CARD_UNBLOCK,
    MODE_DISABLED,
    MODE_LIVE,
    MODE_MIRROR,
)
from app.models.card import CARD_STATUS_ACTIVE, CARD_STATUS_BLOCKED
from app.observability import get_logger
from app.services import bank_connector

_logger = get_logger(__name__)

# Outcomes the caller has to distinguish, because each one needs a different thing said to
# the customer. "unknown" is its own case on purpose: a timed-out block may or may not have
# been applied, and telling the customer either "done" or "failed" would be a guess.
OUTCOME_APPLIED = "applied"
OUTCOME_ALREADY = "already_in_state"
OUTCOME_REFUSED = "refused_by_bank"
OUTCOME_UNAVAILABLE = "bank_unavailable"
OUTCOME_UNKNOWN = "outcome_unknown"
OUTCOME_DISABLED = "capability_disabled"


@dataclass
class CardActionOutcome:
    outcome: str
    # Where the action was carried out: "bank_api" or "local_mirror".
    performed_by: str
    # The card's status now, as far as we can honestly claim.
    status: str | None = None
    # Operator-facing detail. Never shown to a customer verbatim.
    detail: str | None = None

    @property
    def succeeded(self) -> bool:
        return self.outcome in (OUTCOME_APPLIED, OUTCOME_ALREADY)

    @property
    def is_uncertain(self) -> bool:
        return self.outcome == OUTCOME_UNKNOWN


def target_status_for(capability: str) -> str:
    return CARD_STATUS_BLOCKED if capability == CAPABILITY_CARD_BLOCK else CARD_STATUS_ACTIVE


async def get_connector(
    db: AsyncSession, tenant_id, capability: str
) -> TenantActionConnector | None:
    return (
        await db.execute(
            select(TenantActionConnector).where(
                TenantActionConnector.tenant_id == tenant_id,
                TenantActionConnector.capability == capability,
                TenantActionConnector.is_active.is_(True),
            )
        )
    ).scalar_one_or_none()


async def capability_available(db: AsyncSession, tenant_id, capability: str) -> bool:
    """False only when a bank has explicitly switched the capability off.

    No connector row means mirror mode, which is available. This keeps every existing tenant
    working exactly as before this module was introduced.
    """
    connector = await get_connector(db, tenant_id, capability)
    return not (connector is not None and connector.mode == MODE_DISABLED)


def _map_bank_status(connector: TenantActionConnector, raw: object | None) -> str | None:
    """Translate the bank's own status vocabulary into ours."""
    if raw is None:
        return None
    value = str(raw).strip()
    mapping = {str(k).upper(): str(v).upper() for k, v in (connector.status_value_map or {}).items()}
    mapped = mapping.get(value.upper(), value.upper())
    return mapped if mapped in (CARD_STATUS_ACTIVE, CARD_STATUS_BLOCKED) else None


async def _audit(
    db: AsyncSession,
    *,
    bank: TenantBank,
    customer: Customer,
    card: CustomerCard,
    event_type: str,
    data: dict,
) -> None:
    db.add(
        AuditLog(
            tenant_id=bank.id,
            event_type=event_type,
            entity_type="customer_card",
            entity_id=card.id,
            actor_type="customer",
            actor_id=customer.external_id,
            event_data={"channel": "care_chat", **data},
        )
    )


async def set_card_status(
    db: AsyncSession,
    *,
    bank: TenantBank,
    customer: Customer,
    card: CustomerCard,
    capability: str,
    reason: str | None,
) -> CardActionOutcome:
    """Block or unblock ``card``, via the bank's API when one is configured.

    The local row is only written when the action is known to have taken effect. That is the
    whole point of the return type: a customer must never be shown a card as blocked because
    the platform updated its own database while the issuer's authorisation path carried on
    approving payments.
    """
    target = target_status_for(capability)
    if card.status == target:
        return CardActionOutcome(
            outcome=OUTCOME_ALREADY, performed_by="local_mirror", status=card.status
        )

    connector = await get_connector(db, bank.id, capability)
    mode = connector.mode if connector is not None else MODE_MIRROR

    if mode == MODE_DISABLED:
        return CardActionOutcome(
            outcome=OUTCOME_DISABLED,
            performed_by="none",
            status=card.status,
            detail="capability disabled for this tenant",
        )

    if mode == MODE_MIRROR or connector is None:
        _apply_local(card, target, reason, actor="customer")
        await db.flush()
        await _audit(
            db,
            bank=bank,
            customer=customer,
            card=card,
            event_type="CARE_CARD_STATUS_APPLIED",
            data={
                "capability": capability,
                "performed_by": "local_mirror",
                "new_status": card.status,
                "reason": reason,
            },
        )
        return CardActionOutcome(
            outcome=OUTCOME_APPLIED, performed_by="local_mirror", status=card.status
        )

    # ---- live: the bank performs the action -------------------------------------
    idem = bank_connector.new_idempotency_key(
        tenant_id=str(bank.id), capability=capability, subject=card.external_card_id
    )
    values = {
        "card_external_id": card.external_card_id,
        "card_last4": card.last4 or "",
        "customer_external_id": customer.external_id,
        "tenant_id": str(bank.id),
        "target_status": target,
        "reason": (reason or "")[:255],
        "idempotency_key": idem,
    }
    call = await bank_connector.execute(connector, values, idempotency_key=idem)
    audit_data = bank_connector.audit_payload(call, connector)

    if call.ok:
        reported = _map_bank_status(
            connector, bank_connector.extract_path(call.body, connector.response_status_path)
        )
        # A bank that reports a status we did not ask for is not a success. Trust the
        # report over the request: it is the issuer's own view of its own card.
        if reported is not None and reported != target:
            await _audit(
                db,
                bank=bank,
                customer=customer,
                card=card,
                event_type="CARE_CARD_STATUS_MISMATCH",
                data={**audit_data, "expected": target, "reported": reported},
            )
            _apply_local(card, reported, reason, actor="issuer")
            await db.flush()
            return CardActionOutcome(
                outcome=OUTCOME_REFUSED,
                performed_by="bank_api",
                status=reported,
                detail=f"bank reported status {reported}, expected {target}",
            )
        _apply_local(card, target, reason, actor="issuer")
        await db.flush()
        await _audit(
            db,
            bank=bank,
            customer=customer,
            card=card,
            event_type="CARE_CARD_STATUS_APPLIED",
            data={**audit_data, "performed_by": "bank_api", "new_status": card.status},
        )
        return CardActionOutcome(
            outcome=OUTCOME_APPLIED, performed_by="bank_api", status=card.status
        )

    # Failure: the local row is left alone, deliberately.
    await _audit(
        db,
        bank=bank,
        customer=customer,
        card=card,
        event_type="CARE_CARD_STATUS_FAILED",
        data={**audit_data, "performed_by": "bank_api", "unchanged_status": card.status},
    )
    await db.flush()

    if call.http_status is None:
        # No HTTP response at all — timeout or connection failure. The bank may still have
        # applied it, so this is reported as uncertain rather than failed, and the customer
        # is told to expect confirmation instead of being told it did not happen.
        return CardActionOutcome(
            outcome=OUTCOME_UNKNOWN,
            performed_by="bank_api",
            status=card.status,
            detail=call.detail,
        )
    if 400 <= call.http_status < 500:
        return CardActionOutcome(
            outcome=OUTCOME_REFUSED, performed_by="bank_api", status=card.status, detail=call.detail
        )
    return CardActionOutcome(
        outcome=OUTCOME_UNAVAILABLE, performed_by="bank_api", status=card.status, detail=call.detail
    )


#: What a customer typed to ask for this is not a reason, and it is stored in the audit log
#: anyway. Passed through verbatim, a card blocked by somebody typing "unblock my card" — the
#: request that *started* the conversation, before they chose the other action — ended up with
#: "Reason on file: unblock my card" shown back to them beside the word "blocked".
_CANNED_REASON = {
    True: "Blocked at the customer's request in chat",
    False: "Unblocked at the customer's request in chat",
}


def _looks_like_a_reason(text: str | None) -> bool:
    """Whether this explains anything, as opposed to being the customer's own request.

    A reason worth recording comes from an operator or a system ("reported stolen", "issuer
    fraud hold"). A chat message is a request; it belongs in the audit trail, which has it.
    """
    t = " ".join(str(text or "").lower().split())
    if not t:
        return False
    return not any(
        t.startswith(p) or t == p.strip()
        for p in ("block", "unblock", "freeze", "unfreeze", "please block", "please unblock",
                  "can you block", "can you unblock", "i want to block", "i want to unblock",
                  "yes", "no", "do it")
    )


def _apply_local(card: CustomerCard, status: str, reason: str | None, *, actor: str) -> None:
    card.status = status
    blocked = status == CARD_STATUS_BLOCKED
    card.status_reason = (
        (reason or "")[:255] if _looks_like_a_reason(reason) else _CANNED_REASON[blocked]
    )
    card.status_actor = actor
    card.status_changed_at = datetime.now(timezone.utc)


async def sync_cards_from_bank(
    db: AsyncSession,
    *,
    bank: TenantBank,
    customer: Customer,
) -> tuple[int, str | None]:
    """Refresh this customer's local card rows from the bank's ``cards.list`` endpoint.

    Returns ``(cards_seen, error)``. Called from the admin API, not from a chat turn — see
    the module docstring for why reads stay off the hot path.

    The bank's response is expected to be a JSON list of objects, or an object with a list at
    ``response_status_path``. Each entry needs an id; everything else is optional, because a
    card the assistant can name and act on needs only a reference and a status.
    """
    connector = await get_connector(db, bank.id, CAPABILITY_CARD_LIST)
    if connector is None or connector.mode != MODE_LIVE:
        return 0, "no live cards.list connector configured"

    idem = bank_connector.new_idempotency_key(
        tenant_id=str(bank.id), capability=CAPABILITY_CARD_LIST, subject=customer.external_id
    )
    call = await bank_connector.execute(
        connector,
        {
            "customer_external_id": customer.external_id,
            "tenant_id": str(bank.id),
            "idempotency_key": idem,
        },
        idempotency_key=idem,
    )
    if not call.ok:
        return 0, call.detail or "bank call failed"

    payload = call.body
    if connector.response_status_path:
        payload = bank_connector.extract_path(call.body, connector.response_status_path)
    if not isinstance(payload, list):
        return 0, "bank response was not a list of cards"

    existing = {
        c.external_card_id: c
        for c in (
            await db.execute(
                select(CustomerCard).where(
                    CustomerCard.tenant_id == bank.id, CustomerCard.customer_id == customer.id
                )
            )
        )
        .scalars()
        .all()
    }

    seen = 0
    for entry in payload:
        if not isinstance(entry, dict):
            continue
        ref = str(
            entry.get("id") or entry.get("card_id") or entry.get("external_card_id") or ""
        ).strip()
        if not ref:
            continue
        status = _map_bank_status(connector, entry.get("status")) or CARD_STATUS_ACTIVE
        last4 = str(entry.get("last4") or entry.get("last_four") or "").strip()[:4] or None
        card = existing.get(ref)
        if card is None:
            card = CustomerCard(
                tenant_id=bank.id,
                customer_id=customer.id,
                external_card_id=ref,
                status=status,
                status_actor="issuer",
                status_changed_at=datetime.now(timezone.utc),
            )
            db.add(card)
        card.last4 = last4 or card.last4
        brand = entry.get("brand") or entry.get("scheme")
        if brand:
            card.brand = str(brand)[:30]
        card_type = entry.get("type") or entry.get("card_type")
        if card_type:
            card.card_type = str(card_type)[:20]
        if card.status != status:
            card.status = status
            card.status_actor = "issuer"
            card.status_changed_at = datetime.now(timezone.utc)
        seen += 1

    await db.flush()
    _logger.info("bank_cards_synced", tenant_id=str(bank.id), cards=seen)
    return seen, None
