"""What the customer thought, in their own words, kept next to the conversation it is about.

A bank's care team is judged on this and almost never has it: satisfaction usually arrives as a
survey days later, answered by the few people annoyed enough to reply. Asking inside the
conversation, at the moment it ends, is the only time the customer still remembers what happened.

One row per asking. ``escalation_id`` is set when the feedback follows a human handoff, which is
what makes it possible to say how a particular agent is doing rather than only how the assistant is
doing — those are different questions and a single blended score answers neither.

``rating`` is nullable on purpose. Most people reply in words, and forcing a number out of "it was
fine, thanks" would be inventing data; the sentence is the real signal and the number is a
convenience for sorting.
"""
import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.db_types import UuidType

# Where the ask came from, so "how was the agent" is never averaged with "how was the bot".
SOURCE_AFTER_HANDOFF = "after_handoff"
SOURCE_AFTER_CHAT = "after_chat"
FEEDBACK_SOURCES = (SOURCE_AFTER_HANDOFF, SOURCE_AFTER_CHAT)


class CareFeedback(Base):
    __tablename__ = "care_feedback"

    id: Mapped[uuid.UUID] = mapped_column(UuidType(), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UuidType(), ForeignKey("tenant_banks.id", ondelete="CASCADE"), nullable=False
    )
    customer_external_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        UuidType(), ForeignKey("customers.id", ondelete="SET NULL"), nullable=True
    )
    # Both forms of the session, as on care_escalations: the string the client uses and the row.
    session_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    chat_session_id: Mapped[uuid.UUID | None] = mapped_column(
        UuidType(), ForeignKey("chat_sessions.id", ondelete="SET NULL"), nullable=True
    )
    # Set when this followed a handoff, so feedback can be read per agent as well as per bank.
    escalation_id: Mapped[uuid.UUID | None] = mapped_column(
        UuidType(), ForeignKey("care_escalations.id", ondelete="SET NULL"), nullable=True
    )
    # Who was being rated, copied at the time. The agent may be reassigned later; this is a record
    # of who handled it when the customer formed the opinion.
    agent: Mapped[str | None] = mapped_column(String(255), nullable=True)

    rating: Mapped[int | None] = mapped_column(Integer, nullable=True)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    source: Mapped[str] = mapped_column(String(24), default=SOURCE_AFTER_CHAT, nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False
    )

    __table_args__ = (
        # The list is always "this bank's, newest first", and it is paginated, so the index has to
        # cover the sort or every page past the first degrades into a full scan as this grows.
        Index("ix_care_feedback_tenant_created", "tenant_id", "created_at"),
        Index("ix_care_feedback_escalation", "escalation_id"),
    )
