"""Sending a customer a notification, and being honest about whether one was sent.

Three modes, the same shape as ``TenantActionConnector`` — because "we have not wired this up yet"
is a long-lived state and the assistant must not claim otherwise:

  ``live``     — delivered through Expo's push service.
  ``mirror``   — nothing leaves the process; the notification is recorded and reported as mirrored.
                 The default, and what runs locally, so no demo can page a real handset by accident.
  ``disabled`` — switched off for this bank. Callers are told, and say so rather than implying a
                 message is on its way.

The caller always learns which happened, because that decides what the customer is told. "An agent
will message you" is only true when a notification actually went out.

Deliberately not stored: the body of anything sent. A push payload for this product carries a
customer's fraud and account state, and the transcript already lives in the escalation.
"""
from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import CustomerPushToken, TenantBank

logger = logging.getLogger(__name__)

MODE_LIVE = "live"
MODE_MIRROR = "mirror"
MODE_DISABLED = "disabled"
PUSH_MODES = (MODE_LIVE, MODE_MIRROR, MODE_DISABLED)

_EXPO_ENDPOINT = "https://exp.host/--/api/v2/push/send"
# Short: this runs inside a request that an agent is waiting on. A push that is slow to accept must
# not hold up the reply landing in the chat, which is the delivery path that always works.
_EXPO_TIMEOUT_SECONDS = 6

# Expo's own errors for an address that will never work again. Anything else — a timeout, a 502 —
# is transient and must NOT disable a customer's device.
_DEAD_TOKEN_ERRORS = {"DeviceNotRegistered", "InvalidCredentials", "MismatchSenderId"}


@dataclass
class PushResult:
    """What actually happened, in the caller's terms."""

    mode: str
    sent: int = 0
    devices: int = 0
    disabled: List[str] = field(default_factory=list)
    error: str | None = None

    @property
    def delivered(self) -> bool:
        """True only when a real notification left the building.

        Mirror mode returns False on purpose. It is the whole point of the mode: a reply that says
        "we've notified them" after a mirrored send would be the same class of lie as the old
        "someone will be with you shortly".
        """
        return self.mode == MODE_LIVE and self.sent > 0


def resolve_mode(bank: TenantBank) -> str:
    """How this bank's notifications go out. Defaults to mirror — see the module docstring."""
    configured = str((bank.tone_config or {}).get("push_mode") or "").strip().lower()
    return configured if configured in PUSH_MODES else MODE_MIRROR


async def active_tokens(
    db: AsyncSession, bank: TenantBank, customer_external_id: str
) -> List[CustomerPushToken]:
    return list(
        (
            await db.execute(
                select(CustomerPushToken).where(
                    CustomerPushToken.tenant_id == bank.id,
                    CustomerPushToken.customer_external_id == customer_external_id,
                    CustomerPushToken.disabled_at.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )


def _post_to_expo(messages: List[Dict[str, Any]]) -> tuple[list, str | None]:
    """Send a batch. Returns (tickets, error). Never raises."""
    body = json.dumps(messages).encode("utf-8")
    request = urllib.request.Request(
        _EXPO_ENDPOINT,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Accept-Encoding": "identity",
        },
    )
    token = (getattr(settings, "expo_access_token", "") or "").strip()
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=_EXPO_TIMEOUT_SECONDS) as response:
            payload = json.loads(response.read().decode("utf-8"))
        return list(payload.get("data") or []), None
    except urllib.error.HTTPError as exc:
        return [], f"http {exc.code}"
    except Exception as exc:  # noqa: BLE001 - a failed push must never fail the turn that caused it
        return [], str(exc)[:200]


async def notify_customer(
    db: AsyncSession,
    bank: TenantBank,
    customer_external_id: str,
    *,
    title: str,
    body: str,
    data: Dict[str, Any] | None = None,
) -> PushResult:
    """Notify every device this customer has registered.

    Failure is never raised. This is called from inside an agent's reply and from the fraud path,
    and neither should break because a push service is having a bad afternoon — the message is
    already in the chat, which is the delivery route that does not depend on anyone else's uptime.
    """
    mode = resolve_mode(bank)
    if mode == MODE_DISABLED:
        return PushResult(mode=mode)

    try:
        tokens = await active_tokens(db, bank, customer_external_id)
    except SQLAlchemyError:
        logger.warning("push_token_lookup_failed", exc_info=True)
        return PushResult(mode=mode, error="token lookup failed")

    if not tokens:
        # Not an error: most customers will never have granted permission. It is the reason the
        # caller must not promise a notification.
        return PushResult(mode=mode, devices=0)

    if mode == MODE_MIRROR:
        logger.info(
            "push_mirrored tenant=%s customer=%s devices=%d title=%r",
            bank.id, customer_external_id, len(tokens), title[:60],
        )
        return PushResult(mode=mode, devices=len(tokens))

    messages = [
        {
            "to": t.token,
            "title": title,
            "body": body,
            "sound": "default",
            # What the app opens to when tapped. Kept to identifiers — a push payload is stored on
            # the device and shown on a lock screen, so it carries no balances or amounts.
            "data": data or {},
        }
        for t in tokens
    ]
    tickets, error = _post_to_expo(messages)
    if error:
        logger.warning("push_send_failed error=%s devices=%d", error, len(tokens))
        return PushResult(mode=mode, devices=len(tokens), error=error)

    sent = 0
    dead: List[str] = []
    now = datetime.now(timezone.utc)
    for token_row, ticket in zip(tokens, tickets):
        if (ticket or {}).get("status") == "ok":
            sent += 1
            token_row.last_seen_at = now
            continue
        detail = ((ticket or {}).get("details") or {}).get("error")
        if detail in _DEAD_TOKEN_ERRORS:
            # The device is gone. Retiring it here is what stops a deleted app from being pushed to
            # forever, which is how a sender ends up rate-limited.
            token_row.disabled_at = now
            token_row.disabled_reason = str(detail)[:64]
            dead.append(token_row.token[-8:])
    logger.info("push_sent devices=%d ok=%d retired=%d", len(tokens), sent, len(dead))
    return PushResult(mode=mode, sent=sent, devices=len(tokens), disabled=dead)


async def register_token(
    db: AsyncSession,
    bank: TenantBank,
    customer_external_id: str,
    *,
    token: str,
    platform: str,
    app_version: str | None = None,
) -> CustomerPushToken:
    """Record a device, or re-point one that has changed hands.

    The token is the identity, not the customer: a handset passed on or a reinstall can produce the
    same token for a different person, and notifying the previous owner would be a data leak rather
    than a nuisance.
    """
    existing = (
        await db.execute(select(CustomerPushToken).where(CustomerPushToken.token == token))
    ).scalars().first()
    now = datetime.now(timezone.utc)
    if existing is not None:
        existing.tenant_id = bank.id
        existing.customer_external_id = customer_external_id
        existing.platform = platform
        existing.app_version = app_version
        existing.last_seen_at = now
        existing.disabled_at = None
        existing.disabled_reason = None
        await db.flush()
        return existing

    row = CustomerPushToken(
        tenant_id=bank.id,
        customer_external_id=customer_external_id,
        token=token,
        platform=platform,
        app_version=app_version,
        last_seen_at=now,
    )
    db.add(row)
    await db.flush()
    return row


async def disable_token(db: AsyncSession, bank: TenantBank, token: str, reason: str = "customer_opt_out") -> bool:
    row = (
        await db.execute(
            select(CustomerPushToken).where(
                CustomerPushToken.tenant_id == bank.id, CustomerPushToken.token == token
            )
        )
    ).scalars().first()
    if row is None:
        return False
    row.disabled_at = datetime.now(timezone.utc)
    row.disabled_reason = reason[:64]
    await db.flush()
    return True
