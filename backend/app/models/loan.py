"""What the bank lends, and what a customer has asked for. See migration 045 for the reasoning."""
from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.db_types import UuidType

#: Only a person moves an application past `submitted`. Nothing in this codebase writes an
#: approval — the assistant records what was asked for and the bank decides.
STATUS_SUBMITTED = "submitted"
STATUS_UNDER_REVIEW = "under_review"
STATUS_APPROVED = "approved"
STATUS_DECLINED = "declined"
STATUS_WITHDRAWN = "withdrawn"
LOAN_STATUSES = (
    STATUS_SUBMITTED, STATUS_UNDER_REVIEW, STATUS_APPROVED, STATUS_DECLINED, STATUS_WITHDRAWN,
)


class LoanProduct(Base):
    __tablename__ = "loan_products"

    id: Mapped[uuid.UUID] = mapped_column(UuidType(), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UuidType(), ForeignKey("tenant_banks.id", ondelete="CASCADE"), nullable=False
    )
    product_key: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    summary: Mapped[str | None] = mapped_column(Text(), nullable=True)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="GHS")
    min_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    max_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    min_term_months: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    max_term_months: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    annual_rate_pct: Mapped[Decimal | None] = mapped_column(Numeric(6, 3), nullable=True)
    arrangement_fee_pct: Mapped[Decimal | None] = mapped_column(Numeric(6, 3), nullable=True)
    min_age: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    min_months_as_customer: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    requirements: Mapped[dict | None] = mapped_column(JSONB(), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class LoanApplication(Base):
    __tablename__ = "loan_applications"

    id: Mapped[uuid.UUID] = mapped_column(UuidType(), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UuidType(), ForeignKey("tenant_banks.id", ondelete="CASCADE"), nullable=False
    )
    reference_code: Mapped[str] = mapped_column(String(24), nullable=False)
    product_id: Mapped[uuid.UUID | None] = mapped_column(
        UuidType(), ForeignKey("loan_products.id", ondelete="SET NULL"), nullable=True
    )
    #: Copied, not joined. The application must still read correctly after the product is
    #: retired or renamed.
    product_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    product_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    customer_external_id: Mapped[str] = mapped_column(String(128), nullable=False)
    customer_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    term_months: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    quoted_rate_pct: Mapped[Decimal | None] = mapped_column(Numeric(6, 3), nullable=True)
    estimated_monthly: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default=STATUS_SUBMITTED)
    decision_note: Mapped[str | None] = mapped_column(Text(), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    session_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    context: Mapped[dict | None] = mapped_column(JSONB(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
