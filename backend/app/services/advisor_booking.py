"""Booking a customer in with the person who actually handles the product they asked about.

The gap this closes
-------------------
The assistant could explain a mortgage in detail and then finish with "visit the app under
Products, check our website, or call us to speak to a mortgage adviser" — the exact moment a
bank loses a lead it just qualified. The customer has stated an interest, is already
authenticated, and is holding their phone; telling them to go and find a phone number is the
worst possible next step.

Now it books them in with a named person and says who to expect.

What this deliberately does not do
----------------------------------
It does not claim a time. Nothing here writes to anyone's calendar, and pretending otherwise
would be the one unforgivable failure — a customer who believes they have an appointment at
2pm on Friday and turns up to nobody. The customer states a preference, the specialist is
emailed it, and the customer is told the specialist will confirm. The wording throughout keeps
that distinction.

It also never says "booked" unless somebody was actually told. If the email fails, the customer
is told it failed and offered a human, because a booking nobody received is not a booking.
"""
from __future__ import annotations

import base64
import json
import secrets
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import TenantBank
from app.models.action_connector import CAPABILITY_EMAIL_SEND, MODE_DISABLED, MODE_MIRROR
from app.models.product_specialist import (
    MODE_IN_PERSON,
    MODE_ONLINE,
    STATUS_FAILED,
    STATUS_NOTIFIED,
    STATUS_REQUESTED,
    AdvisorBooking,
    ProductSpecialist,
)
from app.config import settings
from app.observability import get_logger
from app.services import email_templates

logger = get_logger(__name__)

# No O/0/I/1 — a reference is read down a phone line and dictated into a calendar invite.
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _reference(prefix: str = "BK") -> str:
    return f"{prefix}-{''.join(secrets.choice(_ALPHABET) for _ in range(5))}"


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _by_key(
    db: AsyncSession, tenant_id: uuid.UUID, keys: list[str]
) -> ProductSpecialist | None:
    if not keys:
        return None
    return (
        await db.execute(
            select(ProductSpecialist)
            .where(
                ProductSpecialist.tenant_id == tenant_id,
                ProductSpecialist.product_key.in_(keys),
                ProductSpecialist.is_active.is_(True),
            )
            .order_by(ProductSpecialist.priority.asc(), ProductSpecialist.created_at.asc())
            .limit(1)
        )
    ).scalars().first()


async def find_specialist(
    db: AsyncSession, tenant_id: uuid.UUID, product_key: str
) -> tuple[ProductSpecialist | None, str | None]:
    """Who handles this product, by rank, and the name to call it in front of the customer.

    `product_key` is whatever the caller has — usually an assistant intent id like MORTGAGE.
    It is resolved through the catalogue first, so a customer who asked about home loans
    reaches whoever the bank staffed on its own "Home loans" entry. Both keys are then tried:
    the resolved product, and the raw intent, because directory rows saved before the catalogue
    existed store the intent id and must keep working.

    Returning (None, None) is a normal answer, not an error: a bank that has not filled in the
    directory should get an assistant that offers a human, not one that invents an adviser.
    """
    from app.services import product_catalogue

    raw = str(product_key or "").strip().upper()
    keys, label = [raw] if raw else [], None
    try:
        products = await product_catalogue.resolve_intents(db, tenant_id, raw)
    except Exception:  # noqa: BLE001 — a catalogue failure must not lose the direct match
        products = []
    if products:
        label = products[0].label
        # Resolved products first: those are the names the customer was shown, so if the bank
        # has staffed both a product and the bare intent, the customer-facing one wins. All of
        # them go in together and the query ranks across the lot, because whoever the bank put
        # at rank 1 for savings should take a savings booking whichever savings account the
        # question matched.
        # Both directions. Resolving MORTGAGE finds the Home loans product, and a directory row
        # saved before the catalogue existed is still filed under MORTGAGE — so asking for
        # HOME_LOANS has to try MORTGAGE too, or the person the screen says is assigned turns
        # out to be unfindable. Product keys first: that is the name the customer was shown.
        resolved = [p.key for p in products]
        for product in products:
            for intent in product.intents:
                if intent not in resolved:
                    resolved.append(intent)
        keys = resolved + [k for k in keys if k not in resolved]
    row = await _by_key(db, tenant_id, keys)
    if row is not None:
        # Name the product the officer is actually filed under, not the first guess.
        for p in products:
            if p.key == row.product_key:
                label = p.label
                break
    return row, label


async def bookable_products(db: AsyncSession, tenant_id: uuid.UUID) -> set[str]:
    """Product keys this bank has staffed. The assistant offers to book only these."""
    rows = (
        await db.execute(
            select(ProductSpecialist.product_key).where(
                ProductSpecialist.tenant_id == tenant_id,
                ProductSpecialist.is_active.is_(True),
            )
        )
    ).all()
    return {r[0] for r in rows}


def _subject(bank: TenantBank, product_label: str, customer_name: str | None) -> str:
    who = customer_name or "A customer"
    return f"[{bank.name}] {who} would like to talk about {product_label.lower()}"


#: The name the HTML refers to the attached logo by. Matches the ``content_id`` in the
#: connector's attachment template; the two have to agree or the image resolves to nothing.
LOGO_CID = "banklogo"

_LOGO_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
              ".gif": "image/gif", ".webp": "image/webp", ".svg": "image/svg+xml"}
#: Providers reject very large attachments and a masthead has no business being one.
_LOGO_MAX_BYTES = 400 * 1024


def _public_logo_url(bank: TenantBank) -> str | None:
    """Absolute URL a mail client can fetch anonymously, or None to use the wordmark.

    Absolute because an email has no origin to resolve a relative path against, and public
    because Gmail fetches images without credentials — the authenticated logo route returns
    401 to it. Only usable when this backend is actually reachable from the internet, which is
    why ``_logo_attachment`` is preferred wherever the provider supports it.
    """
    if not getattr(bank, "logo_path", None):
        return None
    base = (settings.public_base_url or "").rstrip("/")
    if not base:
        return None
    # A loopback address is a URL Gmail resolves against its own servers, where it means
    # nothing. Better to fall back to the wordmark than to send a broken image.
    host = base.split("//", 1)[-1].split("/", 1)[0].split(":", 1)[0].lower()
    if host in ("localhost", "127.0.0.1", "0.0.0.0", "::1", ""):
        return None
    return f"{base}/api/v1/admin/public/tenants/{bank.id}/logo"


def _logo_attachment(bank: TenantBank) -> tuple[str, str, str] | None:
    """(base64 content, filename, mime) for the bank's logo, or None.

    The logo travels inside the message rather than being fetched from a URL. That is what
    makes it work on a backend nobody outside can reach, and it is the better answer even in
    production: a booking email is kept for years, and an image loaded from a link is only as
    permanent as the link. Data URIs would be the obvious way to inline it and are blocked
    outright by Outlook and Gmail on the web; a CID attachment is the form both render.
    """
    path_str = getattr(bank, "logo_path", None)
    if not path_str:
        return None
    from pathlib import Path as _Path

    path = _Path(str(path_str))
    try:
        if not path.is_file() or path.stat().st_size > _LOGO_MAX_BYTES:
            return None
        raw = path.read_bytes()
    except OSError:
        return None
    if not raw:
        return None
    return (
        base64.b64encode(raw).decode("ascii"),
        f"logo{path.suffix.lower() or '.png'}",
        _LOGO_MIME.get(path.suffix.lower(), "application/octet-stream"),
    )


async def _connector_takes_attachments(db: AsyncSession, tenant_id: uuid.UUID) -> bool:
    """Whether this bank's email template has somewhere to put the logo.

    Read off the template itself rather than kept as a flag, so a bank that has not adopted the
    attachment shape keeps the hosted-URL behaviour and nothing has to be migrated.
    """
    from app.services import card_service

    connector = await card_service.get_connector(db, tenant_id, CAPABILITY_EMAIL_SEND)
    if connector is None:
        return False
    try:
        return "{logo_base64}" in json.dumps(connector.request_template or {})
    except (TypeError, ValueError):
        return False


async def create_booking(
    db: AsyncSession,
    *,
    bank: TenantBank,
    customer_external_id: str,
    product_key: str,
    product_label: str,
    preferred_at_text: str | None,
    meeting_mode: str,
    customer_name: str | None = None,
    customer_email: str | None = None,
    customer_phone: str | None = None,
    customer_note: str | None = None,
    session_id: str | None = None,
) -> tuple[AdvisorBooking | None, ProductSpecialist | None, str]:
    """Record the request and tell the specialist.

    Returns (booking, specialist, outcome) where outcome is one of:
      ``notified``   the specialist has been emailed — only this counts as booked
      ``mirrored``   recorded, and the email was suppressed by connector mode
      ``failed``     we could not reach them; the customer must be told
      ``no_owner``   the bank has not named anyone for this product
    """
    specialist, resolved_label = await find_specialist(db, bank.id, product_key)
    if specialist is None:
        return None, None, "no_owner"
    # The bank's own name for the product beats a de-slugged intent id, in the email subject,
    # in the body, and in what the customer is told back.
    product_label = resolved_label or product_label

    booking = AdvisorBooking(
        tenant_id=bank.id,
        reference_code=_reference(),
        customer_external_id=customer_external_id,
        customer_name=customer_name,
        customer_email=customer_email,
        customer_phone=customer_phone,
        product_key=str(product_key).strip().upper(),
        specialist_id=specialist.id,
        specialist_name=specialist.full_name,
        specialist_email=specialist.email,
        preferred_at_text=(preferred_at_text or "").strip()[:200] or None,
        meeting_mode=meeting_mode if meeting_mode in (MODE_ONLINE, MODE_IN_PERSON) else MODE_ONLINE,
        session_id=session_id,
        customer_note=(customer_note or "").strip()[:2000] or None,
        status=STATUS_REQUESTED,
    )
    db.add(booking)
    await db.flush()

    fields = dict(
        bank_name=bank.name,
        specialist_name=specialist.full_name,
        product_label=product_label,
        reference=booking.reference_code,
        customer_name=customer_name or booking.customer_external_id,
        customer_account=booking.customer_external_id,
        customer_email=customer_email,
        customer_phone=customer_phone,
        preferred_when=booking.preferred_at_text or "no preference given",
        meeting_mode=booking.meeting_mode,
        office_location=specialist.office_location,
        customer_note=booking.customer_note,
    )
    # Attach the logo when the bank's provider can carry one; fall back to a hosted URL when it
    # cannot. `cid:` is what the HTML points at in the first case — an ordinary img src as far
    # as the mail client is concerned, resolved against the attachment travelling with it.
    attachment = None
    if await _connector_takes_attachments(db, bank.id):
        attachment = _logo_attachment(bank)
    logo_url = f"cid:{LOGO_CID}" if attachment else _public_logo_url(bank)

    sent, detail = await _send_email(
        db,
        bank=bank,
        to_email=specialist.email,
        to_name=specialist.full_name,
        subject=_subject(bank, product_label, customer_name),
        body=email_templates.booking_email_text(**fields),
        html=email_templates.booking_email_html(logo_url=logo_url, **fields),
        reference=booking.reference_code,
        logo=attachment,
    )
    now = _now()
    booking.updated_at = now
    if sent is True:
        booking.status = STATUS_NOTIFIED
        booking.notified_at = now
        outcome = "notified"
        await _send_customer_copy(
            db,
            bank=bank,
            booking=booking,
            specialist=specialist,
            product_label=product_label,
            customer_name=customer_name,
            customer_email=customer_email,
            logo_url=logo_url,
            attachment=attachment,
        )
    elif sent is None:
        # Mirror mode: recorded on purpose, nothing sent. Still a real booking in the console.
        booking.status = STATUS_NOTIFIED
        booking.notified_at = now
        booking.delivery_detail = detail
        outcome = "mirrored"
    else:
        booking.status = STATUS_FAILED
        booking.delivery_detail = detail[:500] if detail else "email could not be sent"
        outcome = "failed"
    await db.flush()

    logger.info(
        "advisor_booking",
        reference=booking.reference_code,
        product=booking.product_key,
        outcome=outcome,
        mode=booking.meeting_mode,
    )
    return booking, specialist, outcome


async def _send_customer_copy(
    db: AsyncSession,
    *,
    bank: TenantBank,
    booking,
    specialist,
    product_label: str,
    customer_name: str,
    customer_email: str | None,
    logo_url: str | None,
    attachment: tuple[str, str, str] | None,
) -> None:
    """Send the customer their own confirmation. Best effort, by design.

    Called only after the specialist has actually been notified, because this message says
    "we've passed your request on" and that must not be sent when nothing was passed on.

    Every failure is swallowed. The booking is already real and the specialist already has it;
    losing the customer's receipt is a worse outcome than not sending it, but it is a far
    better outcome than turning a completed booking into a failed one because a second email
    bounced. The chat has already given them the reference either way.
    """
    if not (customer_email or "").strip():
        return
    try:
        fields = dict(
            bank_name=bank.name,
            specialist_name=specialist.full_name,
            specialist_job_title=specialist.job_title,
            product_label=product_label,
            reference=booking.reference_code,
            customer_name=customer_name,
            preferred_when=booking.preferred_at_text or "no preference given",
            meeting_mode=booking.meeting_mode,
            office_location=specialist.office_location,
        )
        await _send_email(
            db,
            bank=bank,
            to_email=customer_email,
            to_name=customer_name,
            subject=f"{bank.name}: your {product_label.lower()} enquiry ({booking.reference_code})",
            body=email_templates.customer_booking_email_text(**fields),
            html=email_templates.customer_booking_email_html(logo_url=logo_url, **fields),
            reference=booking.reference_code,
            logo=attachment,
        )
    except Exception as exc:  # noqa: BLE001 - never let the receipt fail the booking
        logger.warning(
            "advisor_booking_customer_copy_failed",
            reference=booking.reference_code,
            error=type(exc).__name__,
        )


async def _send_email(
    db: AsyncSession,
    *,
    bank: TenantBank,
    to_email: str,
    to_name: str,
    subject: str,
    body: str,
    html: str,
    reference: str,
    logo: tuple[str, str, str] | None = None,
) -> tuple[bool | None, str | None]:
    """Hand the message to whatever the bank uses for mail.

    Returns (True, None) sent, (None, reason) deliberately not sent, (False, reason) failed.
    The three are distinct because the customer is told something different for each, and
    collapsing "we chose not to send" into "sent" is how a demo silently becomes a lie.
    """
    from app.services import bank_connector, card_service

    # card_service owns the per-tenant connector lookup; reusing it keeps one definition of
    # "which connector applies" rather than a second copy that drifts.
    connector = await card_service.get_connector(db, bank.id, CAPABILITY_EMAIL_SEND)

    if connector is None or connector.mode == MODE_MIRROR:
        # No provider configured yet, or explicitly mirroring. Log the whole message so a bank
        # can see exactly what would have gone out before they connect anything.
        logger.info(
            "advisor_booking_email_mirrored",
            to=to_email, subject=subject, reference=reference, body_chars=len(body),
        )
        return None, "recorded only — no email provider connected yet"

    if connector.mode == MODE_DISABLED:
        return False, "email sending is switched off for this bank"

    call = await bank_connector.execute(
        connector,
        {
            "to_email": to_email,
            "to_name": to_name,
            "cc": "",
            "subject": subject,
            "body": body,
            "html": html,
            "reference": reference,
            "bank_name": bank.name,
            # Empty when there is no logo, which is what prunes the attachment node out of the
            # request entirely rather than sending one with no content in it.
            "logo_base64": logo[0] if logo else "",
            "logo_filename": logo[1] if logo else "",
            "logo_mime": logo[2] if logo else "",
            "logo_cid": LOGO_CID,
        },
        idempotency_key=f"booking-{reference}",
    )
    if getattr(call, "ok", False):
        return True, None
    return False, getattr(call, "detail", None) or "the bank's email service rejected the message"
