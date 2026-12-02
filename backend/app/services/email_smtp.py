"""SMTP delivery for the ``notifications.email`` connector.

Why this exists alongside the HTTP connector: Resend's sandbox sender
(``onboarding@resend.dev``) will only deliver to the address the Resend account was
registered with, so every customer who is not the account owner gets a 403. Verifying a
domain is the better fix and needs no code — but it needs a domain. SMTP is the way out
when there isn't one yet.

The connector row carries the same ``request_template`` as the Resend one — ``to``, ``from``,
``subject``, ``text``, ``html``, ``attachments`` — so nothing upstream changes. Only the
transport differs, selected by an ``smtp://`` URL.

Deliberately not a general mail library: it sends one message, synchronously, and reports
what happened in the same shape the HTTP path reports. Callers run it off the event loop.
"""
from __future__ import annotations

import base64
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import make_msgid, parseaddr
from typing import Any
from urllib.parse import urlparse


class SmtpMisconfigured(Exception):
    """The connector row cannot produce a valid SMTP send. An operator must fix it."""


def parse_endpoint(url: str) -> tuple[str, int, bool]:
    """``smtp://host:port`` → (host, port, use_implicit_tls).

    Port decides the TLS style, because that is what mail servers actually key off:
    465 is implicit TLS (wrapped from the first byte), 587 and 25 are STARTTLS. Getting
    this the wrong way round produces a hang rather than an error, which is a miserable
    thing to debug, so it is derived rather than configured.
    """
    parsed = urlparse(url)
    if parsed.scheme not in ("smtp", "smtps"):
        raise SmtpMisconfigured(f"expected an smtp:// url, got {parsed.scheme or 'no scheme'}://")
    host = parsed.hostname or ""
    if not host:
        raise SmtpMisconfigured("smtp url has no host")
    port = parsed.port or (465 if parsed.scheme == "smtps" else 587)
    return host, port, port == 465


def _split_address_list(raw: str) -> list[str]:
    """Split an address list on separators that are not inside a quoted name or a <…> address."""
    out: list[str] = []
    buf: list[str] = []
    in_quotes = False
    in_angle = False
    for ch in raw:
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == "<":
            in_angle = True
        elif ch == ">":
            in_angle = False
        if ch in ",;" and not in_quotes and not in_angle:
            out.append("".join(buf))
            buf = []
            continue
        buf.append(ch)
    out.append("".join(buf))
    return [p.strip() for p in out if p.strip()]


def _recipients(value: Any) -> list[str]:
    """Accept a string or a list, as the Resend template shape allows both.

    A string may hold several addresses. "a@x.com, b@y.com" is how every mail client writes a
    Cc line and how the connector templates render one, and treating it as a single address
    made `parseaddr` return nothing at all — so a Cc of two people silently became a Cc of
    none, the header was omitted, and the send reported success for the one address in `to`.

    Split on commas and semicolons, but only outside angle brackets and quotes, so
    `"Mensah, Ama" <ama@bank.com>` stays one recipient rather than becoming two broken ones.
    """
    if value is None:
        return []
    if isinstance(value, str):
        items = _split_address_list(value)
    elif isinstance(value, (list, tuple)):
        items = [str(v) for v in value]
    else:
        raise SmtpMisconfigured(f"'to' must be a string or list, got {type(value).__name__}")
    out = []
    for item in items:
        addr = parseaddr(item)[1]
        if addr and "@" in addr:
            out.append(addr)
    return out


def build_message(body: dict[str, Any], default_from: str | None = None) -> EmailMessage:
    """Turn the connector's rendered JSON body into a MIME message."""
    msg = EmailMessage()

    sender = str(body.get("from") or default_from or "").strip()
    if not sender:
        raise SmtpMisconfigured("no 'from' address in the request template and no SMTP_FROM set")
    to = _recipients(body.get("to"))
    if not to:
        raise SmtpMisconfigured("no usable recipient in 'to'")

    msg["From"] = sender
    msg["To"] = ", ".join(to)
    msg["Subject"] = str(body.get("subject") or "")
    for header, key in (("Cc", "cc"), ("Bcc", "bcc"), ("Reply-To", "reply_to")):
        extra = _recipients(body.get(key))
        if extra:
            msg[header] = ", ".join(extra)

    text = str(body.get("text") or "")
    html = body.get("html")
    # A text part always goes first. A client that cannot render HTML still gets the booking
    # reference, and a message with no plain-text alternative scores worse with spam filters.
    msg.set_content(text or "This message requires an HTML-capable email client.")
    if html:
        msg.add_alternative(str(html), subtype="html")

    for att in body.get("attachments") or []:
        if not isinstance(att, dict):
            continue
        content = att.get("content")
        filename = str(att.get("filename") or "attachment")
        if not content:
            continue
        try:
            raw = base64.b64decode(content, validate=False)
        except Exception:  # noqa: BLE001 - a bad attachment must not lose the email
            continue
        ctype = str(att.get("content_type") or "application/octet-stream")
        maintype, _, subtype = ctype.partition("/")
        cid = att.get("content_id")
        if cid:
            # Inline, so a logo referenced as cid: in the HTML renders in place instead of
            # arriving as a download. Angle brackets are required by RFC 2392; the template
            # supplies the bare id, so add them here rather than making an operator know that.
            cid = str(cid)
            if not cid.startswith("<"):
                cid = f"<{cid}>"
            html_part = msg.get_payload()[-1] if msg.is_multipart() else msg
            try:
                html_part.add_related(
                    raw, maintype=maintype or "image", subtype=subtype or "png",
                    cid=cid, filename=filename,
                )
                continue
            except Exception:  # noqa: BLE001 - fall through to a normal attachment
                pass
        msg.add_attachment(
            raw, maintype=maintype or "application", subtype=subtype or "octet-stream",
            filename=filename,
        )

    if not msg["Message-ID"]:
        msg["Message-ID"] = make_msgid()
    return msg


def send(
    url: str,
    body: dict[str, Any],
    *,
    credentials: str,
    timeout_s: float = 15.0,
    default_from: str | None = None,
) -> tuple[bool, str, list[str]]:
    """Send one message. Returns (ok, operator-facing detail, recipients).

    Never raises for a delivery failure — the caller persists the detail on the row, exactly
    as it does for an HTTP refusal.
    """
    host, port, implicit_tls = parse_endpoint(url)

    username, _, password = str(credentials or "").partition(":")
    if not username or not password:
        raise SmtpMisconfigured(
            "SMTP credentials must be 'username:password' — for Gmail the password is a "
            "16-character App Password, not the account password"
        )

    msg = build_message(body, default_from=default_from or username)

    # The envelope, not just the headers.
    #
    # `build_message` writes Cc and Bcc as headers, which is what a mail client displays. SMTP
    # does not read them: delivery goes to the addresses given to sendmail, and those came from
    # `to` alone. So anybody copied on a message saw their name in the Cc line of a copy they
    # never received — silently, because the send reported success for the one address it did
    # deliver to. Bcc is deliberately in the envelope and not in the headers, which is the
    # difference between a blind copy and a broken one.
    to = _recipients(body.get("to"))
    envelope = list(to)
    for key in ("cc", "bcc"):
        for addr in _recipients(body.get(key)):
            if addr not in envelope:
                envelope.append(addr)

    context = ssl.create_default_context()
    try:
        if implicit_tls:
            server = smtplib.SMTP_SSL(host, port, timeout=timeout_s, context=context)
        else:
            server = smtplib.SMTP(host, port, timeout=timeout_s)
        with server:
            server.ehlo()
            if not implicit_tls:
                server.starttls(context=context)
                server.ehlo()
            server.login(username, password)
            # to_addrs explicitly: send_message would otherwise re-derive recipients from the
            # headers, which reintroduces exactly the Bcc problem this is fixing.
            server.send_message(msg, to_addrs=envelope)
        return True, f"sent to {len(envelope)} recipient(s) via {host}:{port}", envelope
    except smtplib.SMTPAuthenticationError as exc:
        # By far the most common failure, and the message Google returns is unhelpful on its
        # own, so say what it actually means.
        return False, (
            f"SMTP authentication refused ({exc.smtp_code}). For Gmail this is almost always "
            f"a normal account password where a 16-character App Password is required, or "
            f"2-Step Verification not being enabled on the account."
        ), envelope
    except smtplib.SMTPRecipientsRefused as exc:
        return False, f"all recipients refused: {list(exc.recipients)[:3]}", envelope
    except smtplib.SMTPException as exc:
        return False, f"SMTP error: {type(exc).__name__}: {str(exc)[:200]}", envelope
    except OSError as exc:
        return False, f"SMTP transport error: {type(exc).__name__}: {str(exc)[:200]}", envelope
