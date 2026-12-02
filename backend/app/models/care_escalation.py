"""A customer's request to be handed to a human, recorded so the promise can be kept.

Before this table, "Talk to agent" set a boolean on the response, incremented a Prometheus
counter, and told the customer "someone will be with you shortly". Nothing else happened: no
queue, no record an agent could pick up, no way for anyone to know a person was waiting. The
assistant was making a commitment the platform could not honour, most often to someone reporting
fraud.

A row here is the commitment. It carries everything an agent needs to take the conversation over
cold — the transcript, who the customer is, what the fraud engine had decided — because an
escalation that arrives without context makes the customer explain themselves twice, which is the
thing they escalated to avoid.

``reference_code`` is the customer's half of it. They are told it, so the promise becomes
checkable by them rather than a matter of trust, they can quote it on the phone, and the assistant
can answer "any news on my case?" from the row on a later turn.
"""
import uuid
from datetime import datetime

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.db_types import UuidType

# Lifecycle. Deliberately short: a status nobody sets is a status nobody trusts.
STATUS_OPEN = "OPEN"
STATUS_ASSIGNED = "ASSIGNED"
STATUS_RESOLVED = "RESOLVED"
STATUS_CANCELLED = "CANCELLED"
ESCALATION_STATUSES = (STATUS_OPEN, STATUS_ASSIGNED, STATUS_RESOLVED, STATUS_CANCELLED)

# How the handoff was routed, recorded per escalation rather than read from config later: a bank
# that switches modes must not rewrite the history of what its customers were actually told.
#
#   contact_only — no handoff target exists. The customer is given the published phone and email
#                  and promised nothing. The row is still written, so the bank can see the demand
#                  it is not yet serving.
#   queue        — the escalation waits in the platform's own agent inbox.
#   live         — forwarded to the bank's own contact centre or CRM; external_ref holds their
#                  ticket id. Reserved for the connector work; not yet used.
MODE_CONTACT_ONLY = "contact_only"
MODE_QUEUE = "queue"
MODE_LIVE = "live"
ESCALATION_MODES = (MODE_CONTACT_ONLY, MODE_QUEUE, MODE_LIVE)

PRIORITY_NORMAL = "NORMAL"
PRIORITY_HIGH = "HIGH"
ESCALATION_PRIORITIES = (PRIORITY_NORMAL, PRIORITY_HIGH)

# Which desk owns the case.
#
# A bank does not have one queue. General support and fraud are different teams with different
# authority — a care agent explains a charge, a fraud analyst can freeze an account and reverse a
# payment — and mixing them means either the fraud team wades through balance questions or a
# suspected-fraud case waits behind them. Same table, same take/reply/resolve machinery, one
# column deciding whose screen it appears on.
QUEUE_CARE = "care"
QUEUE_FRAUD = "fraud"
ESCALATION_QUEUES = (QUEUE_CARE, QUEUE_FRAUD)


class CareEscalation(Base):
    __tablename__ = "care_escalations"

    id: Mapped[uuid.UUID] = mapped_column(UuidType(), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UuidType(), ForeignKey("tenant_banks.id", ondelete="CASCADE"), nullable=False
    )
    # Short, human-quotable, unique within the bank.
    reference_code: Mapped[str] = mapped_column(String(32), nullable=False)

    # The chat session as the client knows it (a string id), plus the row if one exists. Both,
    # because the string is what appears in the customer's app and the FK is what joins to the
    # transcript.
    session_id: Mapped[str] = mapped_column(String(255), nullable=False)
    chat_session_id: Mapped[uuid.UUID | None] = mapped_column(
        UuidType(), ForeignKey("chat_sessions.id", ondelete="SET NULL"), nullable=True
    )
    customer_external_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        UuidType(), ForeignKey("customers.id", ondelete="SET NULL"), nullable=True
    )

    status: Mapped[str] = mapped_column(String(20), default=STATUS_OPEN, nullable=False)
    priority: Mapped[str] = mapped_column(String(10), default=PRIORITY_NORMAL, nullable=False)
    # Defaults to care so every case written before the fraud desk existed keeps appearing where
    # its agents already look.
    queue: Mapped[str] = mapped_column(
        String(16), default=QUEUE_CARE, server_default=QUEUE_CARE, nullable=False
    )
    mode: Mapped[str] = mapped_column(String(20), default=MODE_CONTACT_ONLY, nullable=False)

    # Why the customer is here: the intent the engine was on and the message that triggered it.
    reason_intent: Mapped[str | None] = mapped_column(String(64), nullable=True)
    trigger_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    channel: Mapped[str | None] = mapped_column(String(30), nullable=True)

    # Snapshots, not live joins. An agent opening this next week must see what the customer saw
    # when they asked for help, not what the account looks like after the fact.
    transcript: Mapped[list] = mapped_column(JSON, default=list)
    context: Mapped[dict] = mapped_column(JSON, default=dict)

    # Set by the bank's own system in live mode.
    external_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)

    assigned_to: Mapped[str | None] = mapped_column(String(255), nullable=True)
    assigned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolution_note: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False
    )
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        # The code is what the customer quotes, so it has to be unambiguous within the bank.
        UniqueConstraint("tenant_id", "reference_code", name="uq_care_escalations_tenant_ref"),
        # The inbox query: this bank's open ones, oldest waiting first.
        Index("ix_care_escalations_tenant_status", "tenant_id", "status", "created_at"),
        Index("ix_care_escalations_session", "tenant_id", "session_id"),
    )
