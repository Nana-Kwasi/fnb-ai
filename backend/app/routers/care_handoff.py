"""Contact-centre handoff: let a bank work escalations in the system it already owns.

Why this exists
---------------
When the assistant hands a conversation to a person, that person has had exactly one place to
work: our admin console. That is fine for a bank with no contact centre and wrong for every
bank that has one — nobody is going to ask a floor of agents already living in Genesys,
Zendesk, Freshdesk or an in-house CRM to watch a second screen all day.

**This does not replace the admin console inbox.** Both read and write the same
``care_escalations`` rows and the same chat thread. A bank can use the console, or their own
system, or one team on each, and the customer sees a single continuous conversation either way.

Designed for the integration a legacy contact centre can actually do
--------------------------------------------------------------------
Polling, not webhooks, is the primary interface. Every ticketing system on earth can call a
URL on a timer; requiring an inbound public endpoint means a firewall change, a TLS cert and a
security review before anyone can try it. A webhook is offered as an optimisation for banks who
want one, never as the price of entry.

Four endpoints, one credential (the bank's existing ``X-API-Key``), and no new identifiers to
learn: cases are addressed by the **reference code the customer was already given on the phone**
rather than by an internal UUID.

    GET  /api/v1/care/handoff/queue              what is waiting
    GET  /api/v1/care/handoff/{reference}        one case, with the conversation
    POST /api/v1/care/handoff/{reference}/reply  say something to the customer
    POST /api/v1/care/handoff/{reference}/close  finish, hand back to the assistant
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.middleware.auth import resolve_tenant
from app.models import AuditLog, ChatMessage, ChatSession, TenantBank
from app.models.care_escalation import (
    QUEUE_CARE,
    STATUS_ASSIGNED,
    STATUS_OPEN,
    STATUS_RESOLVED,
    CareEscalation,
)
from app.services import care_feedback, push_notifications
from app.services.care_escalation import end_handoff

router = APIRouter()

OPEN_STATUSES = (STATUS_OPEN, STATUS_ASSIGNED)


# ── Wire format ───────────────────────────────────────────────────────────────────────
# Deliberately flat and boring. A contact centre maps these onto its own ticket fields, and
# every nested object is another thing that has to be unpacked in a low-code mapper.


class HandoffCase(BaseModel):
    reference: str = Field(description="Quote this to the customer; they already have it.")
    status: str
    priority: str
    queue: str
    customer_id: str | None
    customer_name: str | None = None
    opened_at: datetime
    waiting_minutes: int | None
    assigned_to: str | None
    reason: str | None = Field(default=None, description="The message that triggered the handoff.")
    external_ref: str | None = Field(default=None, description="Your ticket id, once you set one.")


class HandoffMessage(BaseModel):
    author: str = Field(description="customer | assistant | agent")
    text: str
    at: datetime


class HandoffCaseDetail(HandoffCase):
    conversation: List[HandoffMessage]
    context: Dict[str, Any] = Field(
        default_factory=dict,
        description="What the assistant knew: tenure, cards on file, recent fraud activity.",
    )


class ReplyIn(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    external_ref: str | None = Field(
        default=None,
        max_length=128,
        description="Your own ticket id. Stored against the case so the two systems reconcile "
                    "without either side keeping a mapping table.",
    )
    agent_name: str = Field(
        min_length=1,
        max_length=80,
        description="Shown to the customer above the message, so they know who is speaking.",
    )


class CloseIn(BaseModel):
    note: str | None = Field(default=None, max_length=2000, description="Internal. Never shown to the customer.")
    agent_name: str | None = Field(default=None, max_length=80)


class Ack(BaseModel):
    reference: str
    status: str
    delivered: bool
    detail: str | None = None


# ── Helpers ───────────────────────────────────────────────────────────────────────────


async def _find(db: AsyncSession, bank: TenantBank, reference: str) -> CareEscalation:
    """Look a case up by its human reference, scoped to the calling bank.

    Scoping by tenant here is what keeps one bank's API key from reaching another bank's cases
    even if a reference code were guessed — codes are short by design because they are read
    down a phone line.
    """
    row = (
        await db.execute(
            select(CareEscalation).where(
                CareEscalation.tenant_id == bank.id,
                CareEscalation.reference_code == reference.strip().upper(),
            )
        )
    ).scalars().first()
    if row is None:
        raise HTTPException(status_code=404, detail=f"No case with reference {reference}.")
    return row


def _waiting_minutes(row: CareEscalation) -> int | None:
    if row.created_at is None:
        return None
    end = row.resolved_at or datetime.now(timezone.utc)
    start = row.created_at
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    return max(0, int((end - start).total_seconds() // 60))


def _summary(row: CareEscalation) -> HandoffCase:
    return HandoffCase(
        reference=row.reference_code,
        status=row.status,
        priority=row.priority,
        queue=row.queue or QUEUE_CARE,
        customer_id=row.customer_external_id,
        customer_name=(row.context or {}).get("identity", {}).get("name")
        if isinstance(row.context, dict)
        else None,
        opened_at=row.created_at,
        waiting_minutes=_waiting_minutes(row),
        assigned_to=row.assigned_to,
        reason=row.trigger_message,
        external_ref=row.external_ref,
    )


# ── Endpoints ─────────────────────────────────────────────────────────────────────────


@router.get("/handoff/queue", response_model=List[HandoffCase])
async def queue(
    status: str = Query(default="open", description="open | all"),
    queue_name: str | None = Query(default=None, alias="queue", description="care | fraud"),
    limit: int = Query(default=50, ge=1, le=200),
    bank: TenantBank = Depends(resolve_tenant),
    db: AsyncSession = Depends(get_db),
):
    """What is waiting for a person, newest first.

    Poll this. Every thirty seconds is plenty — an escalation is a person waiting, not a market
    tick, and a tighter loop buys nothing but load.
    """
    stmt = select(CareEscalation).where(CareEscalation.tenant_id == bank.id)
    if status != "all":
        stmt = stmt.where(CareEscalation.status.in_(OPEN_STATUSES))
    if queue_name:
        stmt = stmt.where(CareEscalation.queue == queue_name)
    rows = (
        await db.execute(stmt.order_by(CareEscalation.created_at.desc()).limit(limit))
    ).scalars().all()
    return [_summary(r) for r in rows]


@router.get("/handoff/{reference}", response_model=HandoffCaseDetail)
async def case_detail(
    reference: str,
    bank: TenantBank = Depends(resolve_tenant),
    db: AsyncSession = Depends(get_db),
):
    """One case, with the conversation as it stands right now.

    The transcript is read live from the chat rather than from the snapshot taken when the case
    was raised — an agent who replies, steps away and comes back must see their own message.
    """
    row = await _find(db, bank, reference)

    messages: List[HandoffMessage] = []
    if row.chat_session_id is not None:
        msgs = (
            await db.execute(
                select(ChatMessage)
                .where(ChatMessage.session_id == row.chat_session_id)
                .order_by(ChatMessage.created_at.asc())
            )
        ).scalars().all()
        messages = [
            HandoffMessage(
                author={"user": "customer"}.get(m.role, m.role),
                text=m.content or "",
                at=m.created_at,
            )
            for m in msgs
            if (m.content or "").strip()
        ]
    if not messages and isinstance(row.transcript, list):
        # Fall back to the snapshot for cases raised before a session existed.
        messages = [
            HandoffMessage(
                author={"user": "customer"}.get(t.get("role"), t.get("role", "assistant")),
                text=t.get("content", ""),
                at=row.created_at,
            )
            for t in row.transcript
            if t.get("content")
        ]

    base = _summary(row)
    return HandoffCaseDetail(
        **base.model_dump(),
        conversation=messages,
        context=row.context if isinstance(row.context, dict) else {},
    )


@router.post("/handoff/{reference}/reply", response_model=Ack)
async def reply(
    reference: str,
    payload: ReplyIn = Body(...),
    bank: TenantBank = Depends(resolve_tenant),
    db: AsyncSession = Depends(get_db),
):
    """Send the customer a message, into the chat they are already sitting in.

    This is what makes it a handoff rather than a worklist. The message lands in the same
    thread, tagged as coming from a person, with the agent's name attached — a customer must
    never have to guess whether they are talking to a human.

    Replying takes the case if nobody holds it: an agent who has started typing has taken it in
    every sense that matters, and leaving it open invites a second agent into the conversation.
    """
    row = await _find(db, bank, reference)

    if row.chat_session_id is None:
        raise HTTPException(
            status_code=409,
            detail=(
                "This case has no chat session — the customer cannot receive a message here. "
                "Reach them on the phone number in the case context."
            ),
        )
    session = (
        await db.execute(select(ChatSession).where(ChatSession.id == row.chat_session_id))
    ).scalars().first()
    if session is None:
        raise HTTPException(status_code=409, detail="Conversation no longer exists.")

    agent = payload.agent_name.strip()
    db.add(
        ChatMessage(
            session_id=session.id,
            role="agent",  # fits String(10); distinct from "assistant" on purpose
            content=payload.message.strip(),
            intent="AGENT_REPLY",
            confidence=None,
        )
    )

    now = datetime.now(timezone.utc)
    if row.status == STATUS_OPEN:
        row.status = STATUS_ASSIGNED
        row.assigned_at = row.assigned_at or now
    row.assigned_to = row.assigned_to or agent
    if payload.external_ref:
        row.external_ref = payload.external_ref.strip()
    row.updated_at = now

    db.add(
        AuditLog(
            tenant_id=bank.id,
            event_type="CARE_ESCALATION_AGENT_REPLY",
            entity_type="care_escalation",
            entity_id=row.id,
            actor_type="contact_centre",
            actor_id=agent,
            event_data={
                "reference_code": row.reference_code,
                "session_id": row.session_id,
                "chars": len(payload.message),
                "via": "handoff_api",
            },
        )
    )
    await db.flush()

    # The notification carries no detail on purpose: an agent's message can name amounts and
    # cards, and a lock screen is not a private place.
    delivered = False
    try:
        result = await push_notifications.notify_customer(
            db,
            bank,
            row.customer_external_id or "",
            title=f"{agent} replied",
            body="Your bank has replied. Tap to read.",
            data={"type": "agent_reply", "session_id": row.session_id,
                  "reference": row.reference_code},
        )
        delivered = bool(result)
    except Exception:  # noqa: BLE001 — the message is saved; delivery is best effort
        delivered = False

    return Ack(
        reference=row.reference_code,
        status=row.status,
        delivered=delivered,
        detail=None if delivered else "Saved to the conversation; no push device registered.",
    )


@router.post("/handoff/{reference}/close", response_model=Ack)
async def close(
    reference: str,
    payload: CloseIn = Body(default=CloseIn()),
    bank: TenantBank = Depends(resolve_tenant),
    db: AsyncSession = Depends(get_db),
):
    """Finish with the case and hand the conversation back to the assistant.

    Closing matters as much as replying. While a handoff is active the assistant stands down,
    so a case left open is a chat where neither the agent nor the bot will answer — the
    customer types into silence. Closing ends the handoff, tells them their case is done, and
    asks how it went while they still remember.
    """
    row = await _find(db, bank, reference)
    now = datetime.now(timezone.utc)

    if row.chat_session_id is not None:
        session = (
            await db.execute(select(ChatSession).where(ChatSession.id == row.chat_session_id))
        ).scalars().first()
        if session is not None:
            end_handoff(session)
            if not care_feedback.already_asked(session):
                closing = care_feedback.ask_text(bank, after_agent=row.assigned_to)
                db.add(
                    ChatMessage(
                        session_id=session.id,
                        role="assistant",
                        content=closing,
                        intent="FEEDBACK_REQUEST",
                        confidence=None,
                    )
                )
                care_feedback.mark_asked(
                    session,
                    escalation_id=str(row.id),
                    agent=row.assigned_to,
                    source="after_handoff",
                )
                care_feedback.note_asked(session)
                try:
                    await push_notifications.notify_customer(
                        db, bank, row.customer_external_id or "",
                        title="Your case is closed",
                        body="Your bank has finished with your case. Tap to see.",
                        data={"type": "agent_reply", "session_id": row.session_id,
                              "reference": row.reference_code},
                    )
                except Exception:  # noqa: BLE001
                    pass

    row.status = STATUS_RESOLVED
    row.resolution_note = payload.note
    row.resolved_at = now
    row.updated_at = now
    db.add(
        AuditLog(
            tenant_id=bank.id,
            event_type="CARE_ESCALATION_RESOLVED",
            entity_type="care_escalation",
            entity_id=row.id,
            actor_type="contact_centre",
            actor_id=(payload.agent_name or "contact_centre"),
            event_data={
                "reference_code": row.reference_code,
                "waiting_minutes": _waiting_minutes(row),
                "note": (payload.note or "")[:500],
                "via": "handoff_api",
            },
        )
    )
    await db.flush()
    return Ack(reference=row.reference_code, status=row.status, delivered=True)
