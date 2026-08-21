"""Where to reach a customer when they are not looking at the app.

Everything the assistant does today assumes the customer is present: they ask, it answers. That
assumption breaks in exactly the two places where being reachable matters most — an agent replies
to a handoff and the customer never sees it until they reopen the chat, and the fraud engine holds a
payment with no way to ask "was this you?".

A row here is one device signed in as one customer. Several rows per customer is normal — a phone
and a tablet, or a phone they replaced — which is why the token, not the customer, is the identity.

No message content is stored. This is an address book, and it is deliberately dull: the thing that
makes it sensitive is that it links a customer to a device, so it is tenant-scoped and RLS-forced
like everything else that knows who a customer is.
"""
import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.db_types import UuidType

PLATFORM_IOS = "ios"
PLATFORM_ANDROID = "android"
PLATFORM_WEB = "web"
PUSH_PLATFORMS = (PLATFORM_IOS, PLATFORM_ANDROID, PLATFORM_WEB)


class CustomerPushToken(Base):
    __tablename__ = "customer_push_tokens"

    id: Mapped[uuid.UUID] = mapped_column(UuidType(), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UuidType(), ForeignKey("tenant_banks.id", ondelete="CASCADE"), nullable=False
    )
    customer_external_id: Mapped[str] = mapped_column(String(255), nullable=False)
    # The push service's address for this device. Unique across the table: the same physical device
    # can be handed to a different customer, and the token must then belong to whoever registered
    # it last rather than notifying the previous owner.
    token: Mapped[str] = mapped_column(String(512), nullable=False)
    platform: Mapped[str] = mapped_column(String(16), nullable=False)
    app_version: Mapped[str | None] = mapped_column(String(32), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow, nullable=False
    )
    # Touched whenever the app re-registers, which it does on every launch. A token that has not
    # been seen for months is almost certainly a deleted app, and sending to it is how a push
    # provider starts rate-limiting you.
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Set when the push service tells us the token is dead, or when the customer turns
    # notifications off. Kept rather than deleted so a device that comes back can be recognised.
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    disabled_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)

    __table_args__ = (
        UniqueConstraint("token", name="uq_customer_push_tokens_token"),
        Index("ix_customer_push_tokens_customer", "tenant_id", "customer_external_id"),
    )
