"""The bank's product directory, and the appointments the assistant books into it.

See migration 042 for why `product_key` is a care intent id rather than a product name: it is
the join between what the assistant was trained to recognise and who at the bank handles it.
"""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.db_types import UuidType

# How a customer wants to meet. Asked before the specialist is emailed, because it changes what
# the specialist has to arrange and what the customer is told afterwards.
MODE_ONLINE = "online"
MODE_IN_PERSON = "in_person"
MEETING_MODES = (MODE_ONLINE, MODE_IN_PERSON)

# requested — the customer asked and we have not yet told anybody
# notified  — the specialist has been emailed; this is the only state that is really "booked"
# failed    — we could not reach the specialist. The customer is told, not left believing.
STATUS_REQUESTED = "requested"
STATUS_NOTIFIED = "notified"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"
STATUS_COMPLETED = "completed"
BOOKING_STATUSES = (
    STATUS_REQUESTED, STATUS_NOTIFIED, STATUS_FAILED, STATUS_CANCELLED, STATUS_COMPLETED,
)


class ProductSpecialist(Base):
    """A named person who handles one product for one bank."""

    __tablename__ = "product_specialists"

    id: Mapped[uuid.UUID] = mapped_column(UuidType(), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UuidType(), ForeignKey("tenant_banks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    product_key: Mapped[str] = mapped_column(String(64), nullable=False)
    full_name: Mapped[str] = mapped_column(String(160), nullable=False)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    job_title: Mapped[str | None] = mapped_column(String(160), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(40), nullable=True)
    office_location: Mapped[str | None] = mapped_column(String(240), nullable=True)
    # Lower wins. Lets a bank name a primary adviser and a fallback without a second concept.
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)


class AdvisorBooking(Base):
    """One customer, one product, one appointment request."""

    __tablename__ = "advisor_bookings"

    id: Mapped[uuid.UUID] = mapped_column(UuidType(), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UuidType(), ForeignKey("tenant_banks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    reference_code: Mapped[str] = mapped_column(String(32), nullable=False)

    customer_external_id: Mapped[str] = mapped_column(String(255), nullable=False)
    customer_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    customer_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    customer_phone: Mapped[str | None] = mapped_column(String(40), nullable=True)

    product_key: Mapped[str] = mapped_column(String(64), nullable=False)
    specialist_id: Mapped[uuid.UUID | None] = mapped_column(
        UuidType(), ForeignKey("product_specialists.id", ondelete="SET NULL"), nullable=True
    )
    # Copied at booking time so the record survives the specialist being removed.
    specialist_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    specialist_email: Mapped[str | None] = mapped_column(String(320), nullable=True)

    preferred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Verbatim. "Friday afternoon" is a legitimate answer and turning it into a false precision
    # like 2026-08-29T12:00:00 would have the specialist turn up at the wrong time.
    preferred_at_text: Mapped[str | None] = mapped_column(String(200), nullable=True)
    meeting_mode: Mapped[str] = mapped_column(String(20), nullable=False, default=MODE_ONLINE)

    session_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    customer_note: Mapped[str | None] = mapped_column(Text, nullable=True)

    status: Mapped[str] = mapped_column(String(20), nullable=False, default=STATUS_REQUESTED)
    delivery_detail: Mapped[str | None] = mapped_column(String(500), nullable=True)
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
