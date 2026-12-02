"""Payment cards held against a customer.

The platform is not the card issuer — a real bank's cards live in its own card
management system. This table is the *state the care assistant is allowed to see and
act on*: enough to tell a customer which cards they hold, and to record that a block
or unblock was requested, consented to and applied. In a live deployment
``app.services.card_service`` forwards the same action to the bank's card API and this
row is the local mirror plus the audit anchor; locally it is the system of record so
the flow is demonstrable end to end.

Only the masked reference and last four digits are stored. A full PAN is never
accepted, logged or displayed, which keeps the assistant outside PCI scope.
"""
import uuid
from datetime import datetime

from decimal import Decimal
from sqlalchemy import Boolean, String, DateTime, ForeignKey, JSON, Index, Numeric
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.db_types import UuidType

CARD_STATUS_ACTIVE = "ACTIVE"
CARD_STATUS_BLOCKED = "BLOCKED"
CARD_STATUS_EXPIRED = "EXPIRED"
CARD_STATUS_CLOSED = "CLOSED"

# Statuses a customer may move a card between from the chat assistant. EXPIRED and
# CLOSED are terminal and require a human/branch process, so the assistant refuses
# them rather than pretending to act.
CUSTOMER_ACTIONABLE_STATUSES = (CARD_STATUS_ACTIVE, CARD_STATUS_BLOCKED)


class CustomerCard(Base):
    __tablename__ = "customer_cards"

    id: Mapped[uuid.UUID] = mapped_column(UuidType(), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UuidType(), ForeignKey("tenant_banks.id"), nullable=False)
    customer_id: Mapped[uuid.UUID] = mapped_column(UuidType(), ForeignKey("customers.id"), nullable=False)

    # Bank's own card identifier (never a PAN). Unique per tenant.
    external_card_id: Mapped[str] = mapped_column(String(255), nullable=False)
    last4: Mapped[str | None] = mapped_column(String(4), nullable=True)
    brand: Mapped[str | None] = mapped_column(String(30), nullable=True)  # VISA / MASTERCARD / ...
    card_type: Mapped[str] = mapped_column(String(20), default="DEBIT")  # DEBIT / CREDIT / VIRTUAL
    label: Mapped[str | None] = mapped_column(String(60), nullable=True)  # "Everyday debit"

    status: Mapped[str] = mapped_column(String(20), default=CARD_STATUS_ACTIVE, nullable=False)
    status_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Who last moved the status: "customer" (via care), "agent", "fraud_engine", "issuer".
    status_actor: Mapped[str | None] = mapped_column(String(30), nullable=True)
    status_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # ── Controls ────────────────────────────────────────────────────────────────────────
    # A local mirror of what the bank's own system allows, not the authority on it. Nullable
    # throughout: a bank that does not expose limits must produce "we don't hold that here"
    # rather than a confident zero that a customer would read as a blocked card.
    daily_limit: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    limit_currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    online_enabled: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    international_enabled: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    contactless_enabled: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    controls_synced_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    metadata_: Mapped[dict] = mapped_column("metadata", JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow
    )

    __table_args__ = (
        Index("idx_customer_cards_tenant_customer", "tenant_id", "customer_id"),
        Index("uq_customer_cards_tenant_external", "tenant_id", "external_card_id", unique=True),
    )

    @property
    def masked(self) -> str:
        """Display form, e.g. "Visa debit ••••4821"."""
        bits = [b for b in (self.brand, (self.card_type or "").lower()) if b]
        head = " ".join(bits).strip() or "Card"
        return f"{head} ••••{self.last4}" if self.last4 else f"{head} {self.external_card_id}"
