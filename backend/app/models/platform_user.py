from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.db_types import UuidType


class PlatformUser(Base):
    __tablename__ = "platform_users"

    id: Mapped[uuid.UUID] = mapped_column(UuidType(), primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False, index=True)
    #: What a customer is shown when this person joins their chat. Nullable: unset falls back to
    #: the generic "Customer care" rather than a name guessed out of the email address.
    display_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False, default="viewer")
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Brute-force protection: consecutive failures and the lock they caused.
    failed_login_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Second factor (RFC 6238 TOTP). The secret is encrypted with secret_box, never stored raw.
    mfa_secret_encrypted: Mapped[str | None] = mapped_column(String(512), nullable=True)
    mfa_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Tokens issued before this moment are rejected: changing a password, or an admin forcing
    # sign-out, ends every session a thief may already hold.
    sessions_valid_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    tenant_links: Mapped[list["PlatformUserTenant"]] = relationship(
        "PlatformUserTenant",
        back_populates="user",
        cascade="all, delete-orphan",
    )


class PlatformUserTenant(Base):
    __tablename__ = "platform_user_tenants"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UuidType(),
        ForeignKey("platform_users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UuidType(),
        ForeignKey("tenant_banks.id", ondelete="CASCADE"),
        primary_key=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    user: Mapped["PlatformUser"] = relationship("PlatformUser", back_populates="tenant_links")

    __table_args__ = (UniqueConstraint("user_id", "tenant_id", name="uq_platform_user_tenant"),)
