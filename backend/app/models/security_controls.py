"""Crisis controls: account lockdown, bank-wide emergency level, two-person approvals.

Three tables, each answering one question in an incident:

* account_lockdowns       — "this customer is compromised; nothing leaves their account."
* tenant_emergency_states — "this bank is under attack; how far do we pull up the drawbridge?"
* security_change_requests — "someone wants to weaken a protection; has a second person agreed?"
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.db_types import UuidType


class AccountLockdown(Base):
    __tablename__ = "account_lockdowns"

    id: Mapped[uuid.UUID] = mapped_column(UuidType(), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UuidType(), ForeignKey("tenant_banks.id"), nullable=False, index=True)
    customer_id: Mapped[uuid.UUID] = mapped_column(UuidType(), ForeignKey("customers.id"), nullable=False, index=True)
    #: ACTIVE (locked) | RELEASED (unlocked, possibly still in cooldown)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ACTIVE")
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    #: analyst | customer | auto:<signal>
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    locked_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    locked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    released_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: After release, payments from new devices / to new payees still need step-up until this time.
    cooldown_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: observe: recorded as "would have locked" only. enforce: actually locked.
    mode: Mapped[str] = mapped_column(String(16), nullable=False, default="enforce")
    evidence: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class TenantEmergencyState(Base):
    __tablename__ = "tenant_emergency_states"

    tenant_id: Mapped[uuid.UUID] = mapped_column(UuidType(), ForeignKey("tenant_banks.id"), primary_key=True)
    #: NORMAL | HEIGHTENED | LOCKDOWN
    level: Mapped[str] = mapped_column(String(16), nullable=False, default="NORMAL")
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    set_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    set_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: True when the level was raised by the attack detector rather than a person.
    auto: Mapped[bool] = mapped_column(default=False, nullable=False)
    #: The detector's last reading: which signals fired, their values and baselines.
    evidence: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    #: Consecutive evaluations agreeing on escalation (+) or calm (-). Levels move only once a
    #: reading has persisted, so one noisy window cannot interrupt the bank.
    streak: Mapped[int] = mapped_column(default=0, nullable=False)
    #: What enforcement the automatic controls have: observe (log only) | enforce.
    auto_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="enforce")
    last_evaluated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SecurityChangeRequest(Base):
    """A change that weakens protection, waiting for a second person.

    kind: EMERGENCY_LOWER | FRAUD_POLICY_LOOSEN | ACCOUNT_UNLOCK | IP_ALLOWLIST_CHANGE
    """

    __tablename__ = "security_change_requests"

    id: Mapped[uuid.UUID] = mapped_column(UuidType(), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UuidType(), ForeignKey("tenant_banks.id"), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    #: PENDING | APPROVED | REJECTED | EXPIRED
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="PENDING")
    requested_by: Mapped[str] = mapped_column(String(255), nullable=False)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
