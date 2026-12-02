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

from app.auth.permissions import (
    CARE_VIEW,
    CARE_WORK,
    FRAUD_VIEW,
    FRAUD_WORK,
    normalise_role,
)
from app.auth.platform_deps import AdminContext, ensure_tenant_access, require_platform_roles
from app.database import get_db
from app.models import AuditLog, ChatMessage, ChatSession, Customer, TenantBank
from app.services.account_service import fetch_account_profile
from app.services import agent_identity, care_feedback, push_notifications
from app.observability import get_logger
from app.services.care_escalation import end_handoff
from app.models import CareFeedback
from app.models.care_escalation import (
    ESCALATION_QUEUES,
    ESCALATION_STATUSES,
    QUEUE_CARE,
    QUEUE_FRAUD,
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
    # Which desk owns it. Carried on the row as well as being a filter, so a case that is moved
    # between desks is visibly on the other one rather than silently vanishing from a list.
    queue: str = QUEUE_CARE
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


def _require_queue(admin_ctx: AdminContext, queue: str, *, write: bool = False) -> None:
    """The domain boundary — and it has to be checked per request, not per endpoint.

    This router serves both desks off one `queue` parameter: QUEUE_CARE is the customer
    conversation inbox, QUEUE_FRAUD is the fraud desk. A static role dependency cannot separate
    them, so without this a fraud analyst could list, read and reply to every customer chat in
    the bank simply by passing queue=care — the screen would not offer it, but the API would.
    UI-only separation is not separation.

    Write actions need `.work` rather than `.view`: reading a queue to understand volumes is a
    different thing from replying to a customer or resolving their case.
    """
    needed = (
        (FRAUD_WORK if write else FRAUD_VIEW)
        if str(queue).lower() == QUEUE_FRAUD
        else (CARE_WORK if write else CARE_VIEW)
    )
    if not admin_ctx.can(needed):
        raise HTTPException(
            status_code=403,
            detail=(
                f"Your role ({normalise_role(admin_ctx.role)}) has no access to the "
                f"{queue} queue."
            ),
        )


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
        queue=row.queue,
        customer_external_id=row.customer_external_id,
        reason_intent=row.reason_intent,
        trigger_message=row.trigger_message,
        channel=row.channel,
        assigned_to=row.assigned_to,
        created_at=row.created_at,
        waiting_minutes=_waiting_minutes(row),
    )


class Page(BaseModel):
    """One page of results, plus what the caller needs to draw the pager."""

    items: List[Any]
    total: int
    offset: int
    limit: int
    has_more: bool


@router.get("/tenants/{tenant_id}/escalations", response_model=List[EscalationSummary])
async def list_escalations(
    tenant_id: uuid.UUID,
    status: str | None = Query(default=None, description="OPEN, ASSIGNED, RESOLVED or CANCELLED"),
    assigned_to: str | None = Query(default=None),
    q: str | None = Query(default=None, description="Search the reference, customer or message"),
    queue: str = Query(
        default=QUEUE_CARE,
        description="Which desk: care (general support) or fraud. Defaults to care.",
    ),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    admin_ctx: AdminContext = Depends(require_platform_roles({"viewer", "editor", "owner"})),
    db: AsyncSession = Depends(get_db),
):
    """The queue for one bank and one desk, newest first."""
    _require_queue(admin_ctx, queue)
    await _scope_to_tenant(db, admin_ctx, tenant_id)
    if status and status.upper() not in ESCALATION_STATUSES:
        raise HTTPException(status_code=400, detail=f"Unknown status {status!r}")
    if queue not in ESCALATION_QUEUES:
        raise HTTPException(status_code=400, detail=f"Unknown queue {queue!r}")

    # Always filtered by desk. Defaulting to "care" rather than "everything" is deliberate: a
    # fraud case appearing in the general inbox is how it gets picked up by someone without the
    # authority to act on it.
    stmt = select(CareEscalation).where(
        CareEscalation.tenant_id == tenant_id, CareEscalation.queue == queue
    )
    if status:
        stmt = stmt.where(CareEscalation.status == status.upper())
    if assigned_to:
        stmt = stmt.where(CareEscalation.assigned_to == assigned_to)
    if q and q.strip():
        # An agent searches for whatever they have to hand: the reference a customer quoted down
        # the phone, the account id, or half a sentence they remember from the case. All three are
        # matched, case-insensitively, rather than making them pick a field first.
        needle = f"%{q.strip().lower()}%"
        stmt = stmt.where(
            func.lower(CareEscalation.reference_code).like(needle)
            | func.lower(CareEscalation.customer_external_id).like(needle)
            | func.lower(CareEscalation.trigger_message).like(needle)
            | func.lower(CareEscalation.assigned_to).like(needle)
        )
    stmt = stmt.offset(offset)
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
    queue: str = Query(default=QUEUE_CARE, description="care or fraud"),
    admin_ctx: AdminContext = Depends(require_platform_roles({"viewer", "editor", "owner"})),
    db: AsyncSession = Depends(get_db),
):
    """Counts by status, plus how long the oldest unanswered customer has been waiting.

    The waiting figure is the one that matters operationally: a queue of three where someone has
    been waiting two days is in worse shape than a queue of thirty opened this morning.
    """
    _require_queue(admin_ctx, queue)
    await _scope_to_tenant(db, admin_ctx, tenant_id)
    rows = (
        await db.execute(
            select(CareEscalation.status, func.count(CareEscalation.id))  # pylint: disable=not-callable
            .where(CareEscalation.tenant_id == tenant_id, CareEscalation.queue == queue)
            .group_by(CareEscalation.status)
        )
    ).all()
    counts = {status: 0 for status in ESCALATION_STATUSES}
    counts.update({str(s): int(n or 0) for s, n in rows})

    oldest = (
        await db.execute(
            select(func.min(CareEscalation.created_at)).where(
                CareEscalation.tenant_id == tenant_id,
                CareEscalation.queue == queue,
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
    _require_queue(admin_ctx, row.queue, write=False)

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
    _require_queue(admin_ctx, row.queue, write=True)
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
    _require_queue(admin_ctx, row.queue, write=True)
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
    _require_queue(admin_ctx, row.queue, write=True)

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

            # Hand the conversation back out loud. The assistant went silent when the agent took
            # over, so without a message here the customer is left in a chat where the human has
            # stopped and nothing says why — they would keep typing to somebody who has gone.
            #
            # It doubles as the one moment worth asking how it went: they still remember, and the
            # agent they are rating is named on the row.
            bank_row = (
                await db.execute(select(TenantBank).where(TenantBank.id == tenant_id))
            ).scalars().first()
            if bank_row is not None:
                # The name the customer is allowed to see — resolved, never the raw identifier.
                agent_name = await agent_identity.display_name(db, row.assigned_to)
                ask_feedback = not care_feedback.already_asked(session, str(row.id))
                closing = (
                    care_feedback.ask_text(bank_row, agent_name=agent_name)
                    if ask_feedback
                    else care_feedback.handback_text(bank_row, agent_name=agent_name)
                )
                db.add(
                    ChatMessage(
                        session_id=session.id,
                        role="assistant",
                        content=closing,
                        intent="FEEDBACK_REQUEST" if ask_feedback else "HANDBACK",
                        confidence=None,
                    )
                )
                if ask_feedback:
                    care_feedback.mark_asked(
                        session,
                        escalation_id=str(row.id),
                        agent=row.assigned_to,
                        source="after_handoff",
                    )
                    care_feedback.note_asked(session, str(row.id))
                # Tell them it is waiting — the app may be closed, and this is the message that
                # says a human is finished with their case.
                await push_notifications.notify_customer(
                    db,
                    bank_row,
                    row.customer_external_id or "",
                    title="Your case is closed",
                    body="Your bank has finished with your case. Tap to see.",
                    data={"type": "agent_reply", "session_id": row.session_id,
                          "reference": row.reference_code},
                )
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


class FeedbackOut(BaseModel):
    id: uuid.UUID
    customer_external_id: str | None
    customer_name: str | None = None
    rating: int | None
    comment: str | None
    source: str
    agent: str | None
    reference_code: str | None = None
    created_at: datetime


class FeedbackPage(BaseModel):
    items: List[FeedbackOut]
    total: int
    offset: int
    limit: int
    has_more: bool
    # Headline numbers for the page header. Computed over everything, not the page, or they would
    # change as the agent paged through.
    average_rating: float | None = None
    rated_count: int = 0


@router.get("/tenants/{tenant_id}/feedback", response_model=FeedbackPage)
async def list_feedback(
    tenant_id: uuid.UUID,
    q: str | None = Query(default=None, description="Search the comment, customer or agent"),
    source: str | None = Query(default=None, description="after_handoff or after_chat"),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=25, ge=1, le=100),
    admin_ctx: AdminContext = Depends(require_platform_roles({"viewer", "editor", "owner"})),
    db: AsyncSession = Depends(get_db),
):
    """What customers said about their conversations, newest first.

    Paginated from the start rather than when it becomes a problem: this table gains a row per
    conversation, so it outgrows every other table here, and an endpoint that returns "all of it"
    is one that works in a demo and falls over in month three.

    The customer's name is joined per page, not stored on the row — a name can change, and the
    feedback is about the conversation rather than about the name they had that day.
    """
    # Customer feedback is care content — a fraud role has no business reading what customers
    # said about their conversations.
    _require_queue(admin_ctx, QUEUE_CARE)
    await _scope_to_tenant(db, admin_ctx, tenant_id)

    base = select(CareFeedback).where(CareFeedback.tenant_id == tenant_id)
    if source:
        base = base.where(CareFeedback.source == source)
    if q and q.strip():
        needle = f"%{q.strip().lower()}%"
        base = base.where(
            func.lower(CareFeedback.comment).like(needle)
            | func.lower(CareFeedback.customer_external_id).like(needle)
            | func.lower(CareFeedback.agent).like(needle)
        )

    # One subquery, reused. Aggregating with `select(func.avg(CareFeedback.rating))
    # .select_from(base.subquery())` looks equivalent and is not: the column still refers to the
    # base table, so Postgres cross-joins it with the subquery and averages the product. It returns
    # a plausible number on one row and a wrong one on many, which is the worst way for a metric to
    # fail. Aggregate the subquery's own columns.
    filtered = base.subquery()

    total = int(
        (
            await db.execute(
                select(func.count()).select_from(filtered)  # pylint: disable=not-callable
            )
        ).scalar()
        or 0
    )

    rows = list(
        (
            await db.execute(
                base.order_by(CareFeedback.created_at.desc()).offset(offset).limit(limit)
            )
        )
        .scalars()
        .all()
    )

    # Averages over the whole filtered set, so paging does not move the number.
    avg_row = (
        await db.execute(
            select(func.avg(filtered.c.rating), func.count(filtered.c.rating))  # pylint: disable=not-callable
        )
    ).first()
    average = float(avg_row[0]) if avg_row and avg_row[0] is not None else None
    rated = int(avg_row[1] or 0) if avg_row else 0

    # References, so a comment can be traced back to the case it is about.
    refs: Dict[uuid.UUID, str] = {}
    escalation_ids = [r.escalation_id for r in rows if r.escalation_id]
    if escalation_ids:
        for esc in (
            await db.execute(select(CareEscalation).where(CareEscalation.id.in_(escalation_ids)))
        ).scalars().all():
            refs[esc.id] = esc.reference_code

    # Names, one query for the page rather than one per row.
    names: Dict[str, str] = {}
    external_ids = {r.customer_external_id for r in rows if r.customer_external_id}
    if external_ids:
        bank = (
            await db.execute(select(TenantBank).where(TenantBank.id == tenant_id))
        ).scalars().first()
        if bank is not None:
            for customer in (
                await db.execute(
                    select(Customer).where(
                        Customer.tenant_id == tenant_id,
                        Customer.external_id.in_(external_ids),
                    )
                )
            ).scalars().all():
                profile = await fetch_account_profile(db, bank=bank, customer=customer)
                if profile.ok and profile.customer_name:
                    names[customer.external_id] = profile.customer_name

    return FeedbackPage(
        items=[
            FeedbackOut(
                id=r.id,
                customer_external_id=r.customer_external_id,
                customer_name=names.get(r.customer_external_id or ""),
                rating=r.rating,
                comment=r.comment,
                source=r.source,
                agent=r.agent,
                reference_code=refs.get(r.escalation_id) if r.escalation_id else None,
                created_at=r.created_at,
            )
            for r in rows
        ],
        total=total,
        offset=offset,
        limit=limit,
        has_more=offset + len(rows) < total,
        average_rating=round(average, 2) if average is not None else None,
        rated_count=rated,
    )
