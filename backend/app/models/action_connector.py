"""Per-tenant configuration for calling a bank's own API to carry out a customer action.

The care assistant can agree to block a card. Only the bank can actually block it. This
table is how a bank tells the platform where to send that instruction, so onboarding a new
bank's card API is configuration rather than a code change — the same approach
``TenantMapper`` takes for inbound data contracts.

Three modes, because "we have not integrated yet" is a real and long-lived state:

  ``live``     — the instruction is sent to the bank's API and the local card row is only
                 updated once the bank confirms. The bank is the system of record.
  ``mirror``   — no outbound call; the local row is updated directly. This is the
                 development and demo mode, and what runs with no connector configured.
  ``disabled`` — the capability is switched off. The assistant says it cannot perform the
                 action and offers a human, rather than pretending or silently mirroring.

Secrets are never stored here. ``secret_env`` names an environment variable that holds the
credential, so a database dump — or this row on an admin screen — never exposes it.
"""
import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    JSON,
    LargeBinary,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.db_types import UuidType

# Capabilities the platform knows how to drive. Kept as an explicit list so a typo in a
# connector row fails validation instead of silently never matching an action.
CAPABILITY_CARD_BLOCK = "cards.block"
CAPABILITY_CARD_UNBLOCK = "cards.unblock"
CAPABILITY_CARD_LIST = "cards.list"
# Balance is never stored by the platform. It changes with every transaction and the bank's
# core is the only authority on it, so the assistant reads it live or does not state it.
CAPABILITY_ACCOUNT_BALANCE = "accounts.balance"
# Who the account belongs to. The platform stores no customer names — identity is the bank's
# record, and duplicating it would mean a second copy to keep in sync and to protect. The
# assistant reads the name when it needs to greet someone or confirm whose account it is on.
CAPABILITY_ACCOUNT_PROFILE = "accounts.profile"
# Every account this customer holds. The platform keys a customer by a single account id, so
# without this it can only ever see the one account it was handed and cannot answer "how many
# accounts do I have" — inferring "one" from its own key would be a guess that happens to be
# right for single-account customers and silently wrong for everyone else.
CAPABILITY_ACCOUNT_LIST = "accounts.list"

# Sending mail on the bank's behalf. Deliberately a connector like any other rather than a
# separate email-settings table: every bank uses a different provider — Microsoft Graph, the
# Gmail API, SendGrid, Mailgun, or their own relay — and they all reduce to "POST this JSON to
# this URL with this credential", which is exactly what a connector already expresses.
#
# Mirror mode records the message and sends nothing, so a bank can watch what the assistant
# would send before letting it reach their staff. Disabled means the assistant says it cannot
# book rather than booking into a void.
CAPABILITY_EMAIL_SEND = "notifications.email"

# Send a payment fraud held, once its owner has said it was them. The bank keeps the held payment
# and checks ownership; the platform only relays the customer's yes from the chat.
CAPABILITY_PAYMENT_CONFIRM_HELD = "payments.confirm_held"

# Protection mode: pause every outgoing payment for a customer at once, the moment they report
# stolen money or a hacked account. Money can still come in; only the bank can lift it early.
CAPABILITY_ACCOUNT_PROTECT = "accounts.protect"

KNOWN_CAPABILITIES = (
    CAPABILITY_ACCOUNT_PROTECT,
    CAPABILITY_EMAIL_SEND,
    CAPABILITY_CARD_BLOCK,
    CAPABILITY_CARD_UNBLOCK,
    CAPABILITY_CARD_LIST,
    CAPABILITY_ACCOUNT_BALANCE,
    CAPABILITY_ACCOUNT_PROFILE,
    CAPABILITY_ACCOUNT_LIST,
    CAPABILITY_PAYMENT_CONFIRM_HELD,
)

MODE_LIVE = "live"
MODE_MIRROR = "mirror"
MODE_DISABLED = "disabled"
KNOWN_MODES = (MODE_LIVE, MODE_MIRROR, MODE_DISABLED)

AUTH_NONE = "none"
AUTH_BEARER = "bearer"
AUTH_API_KEY = "api_key"
AUTH_BASIC = "basic"
KNOWN_AUTH_TYPES = (AUTH_NONE, AUTH_BEARER, AUTH_API_KEY, AUTH_BASIC)


class TenantActionConnector(Base):
    __tablename__ = "tenant_action_connectors"

    id: Mapped[uuid.UUID] = mapped_column(UuidType(), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UuidType(), ForeignKey("tenant_banks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    capability: Mapped[str] = mapped_column(String(40), nullable=False)
    mode: Mapped[str] = mapped_column(String(10), nullable=False, default=MODE_MIRROR)

    method: Mapped[str] = mapped_column(String(10), nullable=False, default="POST")
    # Supports {placeholders}; see bank_connector.render_template for the available names.
    url_template: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    # JSON body, with the same placeholders substituted into string values.
    request_template: Mapped[dict] = mapped_column(JSON, default=dict)
    static_headers: Mapped[dict] = mapped_column(JSON, default=dict)

    auth_type: Mapped[str] = mapped_column(String(20), nullable=False, default=AUTH_NONE)
    # Header the credential goes in. Defaults per auth_type when blank.
    auth_header: Mapped[str | None] = mapped_column(String(60), nullable=True)
    # NAME of the environment variable holding the credential — never the credential.
    secret_env: Mapped[str | None] = mapped_column(String(120), nullable=True)
    # The credential itself, encrypted (see services/secret_box). Write-only across the API:
    # no endpoint returns it. Used only when the environment variable above is not set, so a
    # deployment that manages secrets outside the database keeps doing exactly that.
    secret_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    secret_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Dotted path to the card status in the bank's response, e.g. "data.card.status".
    # Optional: a 2xx alone is taken as success when this is not set.
    response_status_path: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # Where to find each value the capability needs in the bank's response, as
    # {our_field: "dotted.path"} — e.g. {"balance": "data.available", "currency": "data.ccy"}.
    # Generic rather than one column per field, because every bank names these differently and
    # the alternative is a schema change for each new capability.
    response_map: Mapped[dict] = mapped_column(JSON, default=dict)
    # Values the bank uses for its own statuses, mapped onto ours, e.g. {"FROZEN": "BLOCKED"}.
    status_value_map: Mapped[dict] = mapped_column(JSON, default=dict)

    timeout_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=6000)
    # Retries apply to timeouts and 5xx only. Every attempt reuses one idempotency key, so a
    # retry can never double-apply — the difference between a retry and a second block.
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    verify_tls: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    notes: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow
    )

    __table_args__ = (
        UniqueConstraint("tenant_id", "capability", name="uq_tenant_action_connectors_tenant_capability"),
    )
