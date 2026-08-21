"""The agent inbox: read, take and close the handoffs customers asked for.

A queue nobody can see is the same as no queue, so these endpoints are the other half of
``care_escalations`` — the half that lets a person actually pick one up. They are deliberately
thin: list, open, take, close. An agent tool grows features forever, and none of them matter until
the basic loop works end to end.

Tenant-scoped and RBAC-guarded exactly like the rest of the admin surface: reading a customer's
escalation means reading their transcript and their fraud posture, so it is not less sensitive
than the card endpoints next door.
"""
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text as sa_text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.platform_deps import AdminContext, ensure_tenant_access, require_platform_roles
from app.database import get_db
from app.models import AuditLog, ChatMessage, ChatSession, Customer, TenantBank
from app.services.account_service import fetch_account_profile
from app.services import push_notifications
from app.observability import get_logger
from app.services.care_escalation import end_handoff
from app.models.care_escalation import (
    ESCALATION_STATUSES,
    STATUS_ASSIGNED,
    STATUS_CANCELLED,
    STATUS_OPEN,
    STATUS_RESOLVED,
    CareEscalation,
)

router = APIRouter()
_logger = get_logger(__name__)

class EscalationSummary(BaseModel):
    """One row of the queue. Enough to triage without opening it."""

    id: uuid.UUID
    reference_code: str
    status: str
    priority: str
    mode: str
    customer_external_id: str | None
    reason_intent: str | None
    trigger_message: str | None
    channel: str | None
    assigned_to: str | None
    created_at: datetime | None
    waiting_minutes: int | None = Field(
        default=None,
        description="How long this customer has been waiting. The number an agent triages on.",
    )


class EscalationDetail(EscalationSummary):
    session_id: str
    transcript: List[Dict[str, Any]]
    context: Dict[str, Any]
    external_ref: str | None
    assigned_at: datetime | None
    resolved_at: datetime | None
    resolution_note: str | None


class ReplyIn(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)


class AssignIn(BaseModel):
    assigned_to: str = Field(..., min_length=1, max_length=255)


class ResolveIn(BaseModel):
    resolution_note: str | None = Field(default=None, max_length=4000)
    # Closing without helping is a real outcome (duplicate, customer rang in, test row). Recording
    # it as RESOLVED would inflate the only number that says whether this queue is being served.
    cancelled: bool = False


async def _scope_to_tenant(db: AsyncSession, admin_ctx: AdminContext, tenant_id: uuid.UUID) -> None:
    """Check the caller may see this bank, then bind the connection to it.

    Both halves are load-bearing. ``ensure_tenant_access`` is the authorisation check; the
    ``set_config`` is what makes the query return anything at all. ``care_escalations`` is
    RLS-FORCED and ``Depends(get_db)`` runs as the NOBYPASSRLS app role without a tenant context,
    so every one of these endpoints would have returned an empty queue — measured: 0 rows without
    it, 1 with it — and an empty inbox looks exactly like "no customers are waiting". The statement
    PDF route carries the same note for the same reason.
    """
    await ensure_tenant_access(db, admin_ctx, tenant_id)
    await db.execute(
        sa_text("SELECT set_config('app.tenant_id', :tid, true)"), {"tid": str(tenant_id)}
    )


def _waiting_minutes(row: CareEscalation) -> int | None:
    if row.created_at is None:
        return None
    end = row.resolved_at or datetime.now(timezone.utc)
    created = row.created_at
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    return max(0, int((end - created).total_seconds() // 60))


def _summary(row: CareEscalation) -> EscalationSummary:
    return EscalationSummary(
        id=row.id,
        reference_code=row.reference_code,
        status=row.status,
        priority=row.priority,
        mode=row.mode,
        customer_external_id=row.customer_external_id,
        reason_intent=row.reason_intent,
        trigger_message=row.trigger_message,
        channel=row.channel,
        assigned_to=row.assigned_to,
        created_at=row.created_at,
        waiting_minutes=_waiting_minutes(row),
    )


@router.get("/tenants/{tenant_id}/escalations", response_model=List[EscalationSummary])
async def list_escalations(
    tenant_id: uuid.UUID,
    status: str | None = Query(default=None, description="OPEN, ASSIGNED, RESOLVED or CANCELLED"),
    assigned_to: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    admin_ctx: AdminContext = Depends(require_platform_roles({"viewer", "editor", "owner"})),
    db: AsyncSession = Depends(get_db),
):
    """The queue for one bank, newest first."""
    await _scope_to_tenant(db, admin_ctx, tenant_id)
    if status and status.upper() not in ESCALATION_STATUSES:
        raise HTTPException(status_code=400, detail=f"Unknown status {status!r}")

    stmt = select(CareEscalation).where(CareEscalation.tenant_id == tenant_id)
    if status:
        stmt = stmt.where(CareEscalation.status == status.upper())
    if assigned_to:
        stmt = stmt.where(CareEscalation.assigned_to == assigned_to)
    # Newest first, in every tab, with nothing sorted above it — not priority, not waiting time.
    # An agent reads this list top-down and expects the newest case at the top, the way every inbox
    # they have ever used behaves; a queue that silently reorders itself by an invisible priority
    # rank is one they cannot scan or predict. Urgency still shows on the row as the red dot, so it
    # informs the agent without rearranging the list under them.
    stmt = stmt.order_by(CareEscalation.created_at.desc()).limit(limit)

    rows = list((await db.execute(stmt)).scalars().all())
    return [_summary(r) for r in rows]


@router.get("/tenants/{tenant_id}/escalations/counts")
async def escalation_counts(
    tenant_id: uuid.UUID,
    admin_ctx: AdminContext = Depends(require_platform_roles({"viewer", "editor", "owner"})),
    db: AsyncSession = Depends(get_db),
):
    """Counts by status, plus how long the oldest unanswered customer has been waiting.

    The waiting figure is the one that matters operationally: a queue of three where someone has
    been waiting two days is in worse shape than a queue of thirty opened this morning.
    """
    await _scope_to_tenant(db, admin_ctx, tenant_id)
    rows = (
        await db.execute(
            select(CareEscalation.status, func.count(CareEscalation.id))  # pylint: disable=not-callable
            .where(CareEscalation.tenant_id == tenant_id)
            .group_by(CareEscalation.status)
        )
    ).all()
    counts = {status: 0 for status in ESCALATION_STATUSES}
    counts.update({str(s): int(n or 0) for s, n in rows})

    oldest = (
        await db.execute(
            select(func.min(CareEscalation.created_at)).where(
                CareEscalation.tenant_id == tenant_id,
                CareEscalation.status.in_((STATUS_OPEN, STATUS_ASSIGNED)),
            )
        )
    ).scalar()
    waiting_minutes = None
    if oldest is not None:
        if oldest.tzinfo is None:
            oldest = oldest.replace(tzinfo=timezone.utc)
        waiting_minutes = max(0, int((datetime.now(timezone.utc) - oldest).total_seconds() // 60))

    return {
        "counts": counts,
        "unresolved": counts.get(STATUS_OPEN, 0) + counts.get(STATUS_ASSIGNED, 0),
        "longest_wait_minutes": waiting_minutes,
    }


@router.get("/tenants/{tenant_id}/escalations/{escalation_id}", response_model=EscalationDetail)
async def get_escalation(
    tenant_id: uuid.UUID,
    escalation_id: uuid.UUID,
    admin_ctx: AdminContext = Depends(require_platform_roles({"viewer", "editor", "owner"})),
    db: AsyncSession = Depends(get_db),
):
    """One escalation with the transcript and account context captured when it was raised."""
    await _scope_to_tenant(db, admin_ctx, tenant_id)
    row = (
        await db.execute(
            select(CareEscalation).where(
                CareEscalation.tenant_id == tenant_id, CareEscalation.id == escalation_id
            )
        )
    ).scalars().first()
    if row is None:
        raise HTTPException(status_code=404, detail="Escalation not found")

    # Who the agent is about to talk to, read live rather than from the snapshot. The rest of the
    # context is deliberately frozen at the moment the customer asked for help, but identity is
    # different: it is "who is this", not "what did they see", and a name that changed since is the
    # new name. It also means escalations raised before this existed still show a name.
    #
    # Masked phone and email only. An agent needs enough to verify they are speaking to the right
    # person — "can you confirm the last four digits?" — and the bank's own system remains the place
    # to look up a full number. Copying complete contact details into a second table earns nothing.
    context = dict(row.context or {})
    if row.customer_external_id:
        customer = (
            await db.execute(
                select(Customer).where(
                    Customer.tenant_id == tenant_id,
                    Customer.external_id == row.customer_external_id,
                )
            )
        ).scalars().first()
        bank = (
            await db.execute(select(TenantBank).where(TenantBank.id == tenant_id))
        ).scalars().first()
        if customer is not None and bank is not None:
            profile = await fetch_account_profile(db, bank=bank, customer=customer)
            if profile.ok:
                context["identity"] = {
                    "name": profile.customer_name,
                    "account_name": profile.account_name,
                    "account_id": profile.account_id,
                    "phone": profile.masked_phone,
                    "email": profile.masked_email,
                    "country": profile.country,
                }

    # The LIVE conversation, not the snapshot taken when the escalation was raised.
    #
    # The snapshot is what the customer had said up to the moment they asked for a person, and it
    # stays on the row as the record of that. But an agent who replies and then reopens the case
    # needs to see their own message and anything the customer has said since — with only the
    # snapshot they see a frozen conversation, their reply appears to have vanished, and they send
    # it again. Read from chat_messages, falling back to the snapshot if the session is gone.
    transcript = list(row.transcript or [])
    if row.chat_session_id is not None:
        live = (
            await db.execute(
                select(ChatMessage)
                .where(ChatMessage.session_id == row.chat_session_id)
                .order_by(ChatMessage.created_at.asc())
                .limit(200)
            )
        ).scalars().all()
        if live:
            transcript = [
                {
                    "role": m.role,
                    "content": m.content,
                    "at": m.created_at.isoformat() if m.created_at else None,
                }
                for m in live
            ]

    return EscalationDetail(
        **_summary(row).model_dump(),
        session_id=row.session_id,
        transcript=transcript,
        context=context,
        external_ref=row.external_ref,
        assigned_at=row.assigned_at,
        resolved_at=row.resolved_at,
        resolution_note=row.resolution_note,
    )



@router.post("/tenants/{tenant_id}/escalations/{escalation_id}/reply", response_model=EscalationSummary)
async def reply_to_customer(
    tenant_id: uuid.UUID,
    escalation_id: uuid.UUID,
    payload: ReplyIn,
    admin_ctx: AdminContext = Depends(require_platform_roles({"editor", "owner"})),
    db: AsyncSession = Depends(get_db),
):
    """Send a message to the customer, in the chat they are already sitting in.

    This is what makes the handoff a handoff rather than a worklist: the reply is written into the
    same conversation as ``role="agent"``, so the customer sees it where they asked the question,
    with everything the assistant said still above it.

    Replying takes the case if nobody has. An agent who has started typing to a customer has taken
    it in every sense that matters, and leaving it OPEN invites a second agent into the same
    conversation.
    """
    await _scope_to_tenant(db, admin_ctx, tenant_id)
    row = (
        await db.execute(
            select(CareEscalation).where(
                CareEscalation.tenant_id == tenant_id, CareEscalation.id == escalation_id
            )
        )
    ).scalars().first()
    if row is None:
        raise HTTPException(status_code=404, detail="Escalation not found")
    if row.status in (STATUS_RESOLVED, STATUS_CANCELLED):
        raise HTTPException(status_code=409, detail=f"Escalation is already {row.status}")

    bank = (
        await db.execute(select(TenantBank).where(TenantBank.id == tenant_id))
    ).scalars().first()
    if bank is None:
        raise HTTPException(status_code=404, detail="Tenant not found")

    session = None
    if row.chat_session_id is not None:
        session = (
            await db.execute(select(ChatSession).where(ChatSession.id == row.chat_session_id))
        ).scalars().first()
    if session is None:
        # No conversation to write into means the customer cannot receive this, and pretending
        # otherwise would leave an agent believing they had answered someone.
        raise HTTPException(
            status_code=409,
            detail="This escalation has no chat session; reach the customer on the phone instead.",
        )

    actor = admin_ctx.to_audit_actor()
    db.add(
        ChatMessage(
            session_id=session.id,
            # Fits String(10). The customer must be able to tell a person from the assistant, so
            # this is a distinct role rather than another "assistant" message.
            role="agent",
            content=payload.message.strip(),
            intent="AGENT_REPLY",
            confidence=None,
        )
    )

    now = datetime.now(timezone.utc)
    if row.status == STATUS_OPEN:
        row.status = STATUS_ASSIGNED
        row.assigned_to = row.assigned_to or actor
        row.assigned_at = row.assigned_at or now
    row.updated_at = now
    db.add(
        AuditLog(
            tenant_id=tenant_id,
            event_type="CARE_ESCALATION_AGENT_REPLY",
            entity_type="care_escalation",
            entity_id=row.id,
            actor_type="admin",
            actor_id=actor,
            event_data={
                "reference_code": row.reference_code,
                "session_id": row.session_id,
                "chars": len(payload.message),
            },
        )
    )
    await db.flush()

    # Tell the customer something arrived. This is the gap the whole push feature exists to close:
    # an agent could reply into the chat and the customer would not know until they happened to
    # reopen it, which for a fraud case can be the next morning.
    #
    # The notification deliberately carries no detail — an agent's message can name amounts and
    # cards, and a lock screen is not a private place. It says someone replied and opens the chat.
    push = await push_notifications.notify_customer(
        db,
        bank,
        row.customer_external_id or "",
        title="Your bank replied",
        body="An agent has answered your message. Tap to read it.",
        data={"type": "agent_reply", "session_id": row.session_id, "reference": row.reference_code},
    )
    if push.error:
        # Worth a line, never worth failing the reply over: the message is already in the chat.
        _logger.info(
            "escalation_reply_push_failed",
            reference=row.reference_code,
            error=push.error,
        )
    return _summary(row)


@router.post("/tenants/{tenant_id}/escalations/{escalation_id}/assign", response_model=EscalationSummary)
async def assign_escalation(
    tenant_id: uuid.UUID,
    escalation_id: uuid.UUID,
    payload: AssignIn,
    admin_ctx: AdminContext = Depends(require_platform_roles({"editor", "owner"})),
    db: AsyncSession = Depends(get_db),
):
    """Take an escalation, so two agents don't work the same customer."""
    await _scope_to_tenant(db, admin_ctx, tenant_id)
    row = (
        await db.execute(
            select(CareEscalation).where(
                CareEscalation.tenant_id == tenant_id, CareEscalation.id == escalation_id
            )
        )
    ).scalars().first()
    if row is None:
        raise HTTPException(status_code=404, detail="Escalation not found")
    if row.status in (STATUS_RESOLVED, STATUS_CANCELLED):
        raise HTTPException(status_code=409, detail=f"Escalation is already {row.status}")
    # Reassignment is allowed (handovers happen); taking someone else's silently is not.
    if row.assigned_to and row.assigned_to != payload.assigned_to and row.status == STATUS_ASSIGNED:
        raise HTTPException(
            status_code=409,
            detail=f"Already assigned to {row.assigned_to}; unassign or resolve it first",
        )

    now = datetime.now(timezone.utc)
    row.assigned_to = payload.assigned_to
    row.assigned_at = now
    row.status = STATUS_ASSIGNED
    row.updated_at = now
    db.add(
        AuditLog(
            tenant_id=tenant_id,
            event_type="CARE_ESCALATION_ASSIGNED",
            entity_type="care_escalation",
            entity_id=row.id,
            actor_type="admin",
            actor_id=admin_ctx.to_audit_actor(),
            event_data={"reference_code": row.reference_code, "assigned_to": payload.assigned_to},
        )
    )
    # Flush, do not commit. The RLS context is bound with set_config(..., true), which is
    # transaction-local: committing here would drop it mid-request, and the refresh that used to
    # follow then failed with "Could not refresh instance" because the row was no longer visible
    # to its own session. get_db commits once the response is built.
    await db.flush()
    return _summary(row)


@router.post("/tenants/{tenant_id}/escalations/{escalation_id}/resolve", response_model=EscalationSummary)
async def resolve_escalation(
    tenant_id: uuid.UUID,
    escalation_id: uuid.UUID,
    payload: ResolveIn,
    admin_ctx: AdminContext = Depends(require_platform_roles({"editor", "owner"})),
    db: AsyncSession = Depends(get_db),
):
    """Close it, recording what was done — or cancel it, which is not the same thing."""
    await _scope_to_tenant(db, admin_ctx, tenant_id)
    row = (
        await db.execute(
            select(CareEscalation).where(
                CareEscalation.tenant_id == tenant_id, CareEscalation.id == escalation_id
            )
        )
    ).scalars().first()
    if row is None:
        raise HTTPException(status_code=404, detail="Escalation not found")

    now = datetime.now(timezone.utc)
    row.status = STATUS_CANCELLED if payload.cancelled else STATUS_RESOLVED
    row.resolution_note = payload.resolution_note
    # Hand the conversation back. The bot stands down for the duration of a handoff, so a closed
    # case with the flag still set is a chat where neither the agent nor the assistant will answer.
    if row.chat_session_id is not None:
        session = (
            await db.execute(select(ChatSession).where(ChatSession.id == row.chat_session_id))
        ).scalars().first()
        if session is not None:
            end_handoff(session)
    row.resolved_at = now
    row.updated_at = now
    db.add(
        AuditLog(
            tenant_id=tenant_id,
            event_type="CARE_ESCALATION_CANCELLED" if payload.cancelled else "CARE_ESCALATION_RESOLVED",
            entity_type="care_escalation",
            entity_id=row.id,
            actor_type="admin",
            actor_id=admin_ctx.to_audit_actor(),
            event_data={
                "reference_code": row.reference_code,
                "waiting_minutes": _waiting_minutes(row),
                "note": (payload.resolution_note or "")[:500],
            },
        )
    )
    # Flush, do not commit. The RLS context is bound with set_config(..., true), which is
    # transaction-local: committing here would drop it mid-request, and the refresh that used to
    # follow then failed with "Could not refresh instance" because the row was no longer visible
    # to its own session. get_db commits once the response is built.
    await db.flush()
    return _summary(row)
