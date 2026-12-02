"""Execute a configured outbound call to a bank's own API.

This is the transport layer under ``card_service``. It takes a ``TenantActionConnector``
row, a set of substitution values, and performs the HTTP call — nothing about cards is known
here, so the same engine serves whatever capability is configured next.

The rules it enforces are the ones that matter when a request moves money or spend:

* **One idempotency key per logical action, reused across retries.** A timeout does not tell
  you whether the bank acted. Retrying with the same key means the bank can recognise the
  duplicate; retrying with a new key would be a second instruction, and a second block or a
  second unblock is a real incident. Retries are therefore limited to timeouts and 5xx —
  never a 4xx, which is a definitive refusal.
* **Failure is reported, never assumed away.** There is no path here that returns success on
  a non-2xx. The caller must be able to tell the customer the truth.
* **Secrets stay out of the database and out of the logs.** The connector names an
  environment variable; this module reads it at call time and redacts every credential from
  what it returns for auditing.
* **No placeholder is interpolated into a URL unescaped.** Values are percent-encoded, so a
  card reference containing a slash or a query character cannot rewrite the path it is
  substituted into.
"""
from __future__ import annotations

import base64
import json
import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from app.models.action_connector import (
    AUTH_API_KEY,
    AUTH_BASIC,
    AUTH_BEARER,
    AUTH_NONE,
    TenantActionConnector,
)
from app.observability import get_logger

_logger = get_logger(__name__)

# Header names used when a connector does not name one.
_DEFAULT_AUTH_HEADERS = {
    AUTH_BEARER: "Authorization",
    AUTH_API_KEY: "X-API-Key",
    AUTH_BASIC: "Authorization",
}

# Anything matching these header names is replaced before the call is recorded.
_SENSITIVE_HEADERS = {"authorization", "x-api-key", "api-key", "x-auth-token", "proxy-authorization"}

_REDACTED = "***redacted***"


@dataclass
class ConnectorCall:
    """What happened on one outbound attempt, in a form safe to persist."""

    ok: bool
    http_status: int | None = None
    # Parsed JSON body when the bank returned JSON, else None.
    body: Any | None = None
    # Short operator-facing reason. Never shown verbatim to a customer.
    detail: str | None = None
    latency_ms: int = 0
    attempts: int = 0
    idempotency_key: str | None = None
    request_url: str | None = None
    request_method: str | None = None
    redacted_headers: dict[str, str] = field(default_factory=dict)


class ConnectorMisconfigured(Exception):
    """The connector row cannot produce a valid request. An operator must fix it."""


def new_idempotency_key(*, tenant_id: str, capability: str, subject: str) -> str:
    """A key that is stable for one logical action and unique across actions.

    Derived from a random component rather than the action's inputs on purpose: a customer
    who blocks a card, unblocks it, then blocks it again is issuing three distinct
    instructions, and hashing the inputs would collapse the first and third into one.
    """
    return f"{capability}:{tenant_id[:8]}:{subject[:24]}:{uuid.uuid4().hex[:16]}"


def render_template(template: str, values: dict[str, str], *, url_encode: bool) -> str:
    """Substitute ``{name}`` placeholders.

    ``url_encode`` percent-encodes each value, which is required for anything going into a
    URL: an unescaped ``../`` or ``?`` in a card reference would otherwise change which
    endpoint gets called.

    An unknown placeholder is a configuration error and raises, rather than being left in
    the request as a literal ``{card_id}`` for the bank to reject confusingly.
    """
    out = template or ""
    for key, raw in values.items():
        token = "{" + key + "}"
        if token not in out:
            continue
        value = "" if raw is None else str(raw)
        out = out.replace(token, quote(value, safe="") if url_encode else value)
    if "{" in out and "}" in out:
        leftover = out[out.index("{") : out.index("}") + 1]
        if leftover.strip("{}").replace("_", "").isalnum():
            raise ConnectorMisconfigured(f"unknown placeholder {leftover} in connector template")
    return out


#: Marker for a node the caller may not always have a value for. A dict carrying
#: ``"_require": "logo_base64"`` is dropped from the request whenever that value is missing or
#: empty, and the marker itself never reaches the provider.
_OMIT = object()
REQUIRE_KEY = "_require"


def _render_json(node: Any, values: dict[str, str]) -> Any:
    """Substitute placeholders through a JSON body, preserving non-string types.

    A node may declare a value it depends on, and is dropped when that value is absent:

        "attachments": [
          {"_require": "logo_base64", "filename": "logo.png", "content": "{logo_base64}"}
        ]

    Without this an optional block has to be either always present or never, and "always" means
    a bank with no logo sends an attachment with empty content — which providers reject, so one
    missing logo would fail the whole booking email rather than just losing the picture.
    """
    if isinstance(node, str):
        return render_template(node, values, url_encode=False)
    if isinstance(node, dict):
        required = node.get(REQUIRE_KEY)
        if isinstance(required, str) and not str(values.get(required) or "").strip():
            return _OMIT
        rendered = {
            k: _render_json(v, values) for k, v in node.items() if k != REQUIRE_KEY
        }
        return {k: v for k, v in rendered.items() if v is not _OMIT}
    if isinstance(node, list):
        return [v for v in (_render_json(x, values) for x in node) if v is not _OMIT]
    return node


def resolve_credential(connector: TenantActionConnector) -> str:
    """The credential for this connector, from the environment or the encrypted column.

    The environment wins. A deployment that already sets the variable keeps behaving exactly as
    it did, and an operator using a secrets manager is never overridden by something a console
    user typed months ago — the host is the more authoritative of the two, and silently
    preferring the database would make that impossible to reason about.

    Raises ConnectorMisconfigured when neither is usable, naming which, because "auth is
    configured and no credential is present" is a deployment fault an operator can fix in
    seconds once told and can hunt for hours when not.
    """
    env_name = (connector.secret_env or "").strip()
    if env_name:
        from_env = os.getenv(env_name, "")
        if from_env:
            return from_env

    stored = getattr(connector, "secret_ciphertext", None)
    if stored:
        from app.services import secret_box

        value = secret_box.decrypt(stored)
        if value:
            return value
        raise ConnectorMisconfigured(
            "the stored credential could not be decrypted — CONNECTOR_SECRET_KEY has probably "
            "changed; re-enter it in the console"
        )

    if env_name:
        raise ConnectorMisconfigured(
            f"environment variable {env_name} is empty or unset, and no credential is stored"
        )
    raise ConnectorMisconfigured(
        "auth is configured but no credential is stored and no secret_env is named"
    )


def _auth_headers(connector: TenantActionConnector) -> dict[str, str]:
    auth_type = (connector.auth_type or AUTH_NONE).lower()
    if auth_type == AUTH_NONE:
        return {}
    secret = resolve_credential(connector)
    header = (connector.auth_header or _DEFAULT_AUTH_HEADERS.get(auth_type) or "Authorization").strip()
    if auth_type == AUTH_BEARER:
        return {header: f"Bearer {secret}"}
    if auth_type == AUTH_API_KEY:
        return {header: secret}
    if auth_type == AUTH_BASIC:
        # Accepts "user:password" in the environment variable.
        token = base64.b64encode(secret.encode("utf-8")).decode("ascii")
        return {header: f"Basic {token}"}
    raise ConnectorMisconfigured(f"unsupported auth_type '{auth_type}'")


def _redact(headers: dict[str, str]) -> dict[str, str]:
    return {k: (_REDACTED if k.lower() in _SENSITIVE_HEADERS else v) for k, v in headers.items()}


def extract_path(body: Any, dotted: str | None) -> Any | None:
    """Read ``a.b.c`` out of a parsed JSON body, or None if it is not there."""
    if not dotted or body is None:
        return None
    node: Any = body
    for part in dotted.split("."):
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
        else:
            return None
    return node


def _reject_detail(status: int, parsed: Any | None, raw: str) -> str:
    """The status code plus whatever the provider said about it.

    "bank returned HTTP 403" is true and useless. Every provider worth integrating explains a
    refusal in the body, and that sentence is the whole diagnosis — Resend answers a 403 with
    "You can only send testing emails to your own email address", which tells an administrator
    to go and verify a domain. Without it the console shows a bare status code and the only way
    to find out why a booking failed is to reproduce it by hand with curl.

    Truncated, because this is stored on the booking row and rendered in a table cell, and some
    providers answer with a whole HTML error page.
    """
    said = ""
    if isinstance(parsed, dict):
        for key in ("message", "error", "detail", "description", "error_description"):
            v = parsed.get(key)
            if isinstance(v, str) and v.strip():
                said = v.strip()
                break
            if isinstance(v, dict):
                inner = v.get("message") or v.get("detail")
                if isinstance(inner, str) and inner.strip():
                    said = inner.strip()
                    break
    if not said:
        text = " ".join(str(raw or "").split())
        if text and not text.lstrip().startswith("<"):
            said = text
    base = f"bank returned HTTP {status}"
    return f"{base}: {said[:300]}" if said else base


async def _execute_smtp(
    connector: TenantActionConnector,
    values: dict[str, str],
    url: str,
    *,
    idempotency_key: str,
) -> ConnectorCall:
    """Deliver the rendered body over SMTP, reporting in the HTTP path's shape.

    No retries. An SMTP failure is authentication, a refused recipient or a refused
    connection — none of which a second identical attempt fixes, and a resend that *did*
    succeed would deliver the message twice, because SMTP has no idempotency key.
    """
    import asyncio

    from app.services import email_smtp
    from app.services.email_smtp import SmtpMisconfigured

    t0 = time.perf_counter()
    try:
        body = _render_json(dict(connector.request_template or {}), values) or {}
        credentials = _smtp_credentials(connector)
        ok, detail, recipients = await asyncio.to_thread(
            email_smtp.send,
            url,
            body,
            credentials=credentials,
            timeout_s=max(0.5, (connector.timeout_ms or 15000) / 1000),
            default_from=os.getenv("SMTP_FROM") or None,
        )
    except (ConnectorMisconfigured, SmtpMisconfigured) as exc:
        _logger.error(
            "bank_connector_misconfigured", capability=connector.capability, error=str(exc)
        )
        return ConnectorCall(
            ok=False,
            detail=f"connector misconfigured: {exc}",
            idempotency_key=idempotency_key,
            request_url=url,
            request_method="SMTP",
        )

    call = ConnectorCall(
        ok=ok,
        detail=detail,
        latency_ms=int((time.perf_counter() - t0) * 1000),
        attempts=1,
        idempotency_key=idempotency_key,
        request_url=url,
        request_method="SMTP",
        # The credential never reaches this dict; only the account it authenticated as.
        redacted_headers={"smtp_recipients": str(len(recipients))},
    )
    if ok:
        _logger.info(
            "bank_connector_smtp_sent",
            capability=connector.capability,
            recipients=len(recipients),
            latency_ms=call.latency_ms,
        )
    else:
        _logger.error(
            "bank_connector_smtp_failed", capability=connector.capability, error=detail
        )
    return call


def _smtp_credentials(connector: TenantActionConnector) -> str:
    """``username:password`` for the SMTP login, from the connector's ``secret_env``.

    Reuses the same field the HTTP auth path uses, so there is one place an operator looks
    for "where does this connector's credential come from".
    """
    return resolve_credential(connector)


async def execute(
    connector: TenantActionConnector,
    values: dict[str, str],
    *,
    idempotency_key: str,
) -> ConnectorCall:
    """Perform the configured request. Never raises for a transport or HTTP failure."""
    import httpx

    try:
        # Optional email fields default to empty. A template edit added "{cc}" and every sender
        # that did not pass one — the adviser booking among them — failed with "unknown
        # placeholder", silently, for weeks. A blank copy line is the right default.
        if connector.capability == "notifications.email":
            values = {"cc": "", "bcc": "", "reply_to": "", **values}
        url = render_template(connector.url_template, values, url_encode=True)
        # SMTP is a separate transport, not a URL scheme httpx can speak. Branched here, before
        # the https check, so an operator configures email the same way as everything else:
        # one connector row, same request_template, only the URL differs.
        if url.lower().startswith(("smtp://", "smtps://")):
            return await _execute_smtp(connector, values, url, idempotency_key=idempotency_key)
        if not url.lower().startswith("https://"):
            # Plain HTTP would put a bank credential and a customer's card reference on the
            # wire in clear. Localhost is allowed so a bank's API can be stubbed in dev.
            host = url.split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0]
            if not (url.lower().startswith("http://") and host in ("localhost", "127.0.0.1")):
                raise ConnectorMisconfigured("url_template must be https (http allowed only on localhost)")
        body = _render_json(dict(connector.request_template or {}), values) or None
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            # Sent under both spellings: there is no single standard, and banks split
            # roughly evenly between the two.
            "Idempotency-Key": idempotency_key,
            "X-Idempotency-Key": idempotency_key,
            **{str(k): str(v) for k, v in (connector.static_headers or {}).items()},
            **_auth_headers(connector),
        }
    except ConnectorMisconfigured as exc:
        _logger.error("bank_connector_misconfigured", capability=connector.capability, error=str(exc))
        return ConnectorCall(
            ok=False,
            detail=f"connector misconfigured: {exc}",
            idempotency_key=idempotency_key,
            request_method=connector.method,
        )

    method = (connector.method or "POST").upper()
    timeout_s = max(0.5, (connector.timeout_ms or 6000) / 1000)
    attempts_allowed = 1 + max(0, min(int(connector.max_retries or 0), 3))
    redacted = _redact(headers)
    t0 = time.perf_counter()
    last: ConnectorCall | None = None

    async with httpx.AsyncClient(timeout=timeout_s, verify=bool(connector.verify_tls)) as client:
        for attempt in range(1, attempts_allowed + 1):
            try:
                resp = await client.request(
                    method,
                    url,
                    json=body if method in ("POST", "PUT", "PATCH") else None,
                    params=body if method == "GET" and body else None,
                    headers=headers,
                )
            except Exception as exc:  # noqa: BLE001 - transport failure of any kind
                last = ConnectorCall(
                    ok=False,
                    detail=f"transport error: {type(exc).__name__}",
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                    attempts=attempt,
                    idempotency_key=idempotency_key,
                    request_url=url,
                    request_method=method,
                    redacted_headers=redacted,
                )
                # A timeout leaves the outcome genuinely unknown, so retrying is only safe
                # because the idempotency key is unchanged.
                if attempt < attempts_allowed:
                    continue
                _logger.error(
                    "bank_connector_transport_failed",
                    capability=connector.capability,
                    attempts=attempt,
                    error=type(exc).__name__,
                )
                return last

            parsed: Any | None
            try:
                parsed = resp.json()
            except ValueError:
                parsed = None

            call = ConnectorCall(
                ok=200 <= resp.status_code < 300,
                http_status=resp.status_code,
                body=parsed,
                latency_ms=int((time.perf_counter() - t0) * 1000),
                attempts=attempt,
                idempotency_key=idempotency_key,
                request_url=url,
                request_method=method,
                redacted_headers=redacted,
            )
            if call.ok:
                _logger.info(
                    "bank_connector_ok",
                    capability=connector.capability,
                    http_status=resp.status_code,
                    latency_ms=call.latency_ms,
                    attempts=attempt,
                )
                return call

            call.detail = _reject_detail(resp.status_code, parsed, resp.text)
            # 5xx is the bank having a bad time; retry. 4xx is the bank saying no, and
            # repeating a refused instruction only wastes the customer's time.
            if resp.status_code >= 500 and attempt < attempts_allowed:
                last = call
                continue
            _logger.warning(
                "bank_connector_rejected",
                capability=connector.capability,
                http_status=resp.status_code,
                attempts=attempt,
            )
            return call

    return last or ConnectorCall(
        ok=False, detail="no attempt completed", idempotency_key=idempotency_key
    )


def audit_payload(call: ConnectorCall, connector: TenantActionConnector) -> dict[str, Any]:
    """The record of an outbound attempt, safe to persist in audit_logs.

    The response body is truncated rather than stored whole: it is a third party's payload of
    unknown size and unknown sensitivity, and the audit needs evidence of what happened, not
    a copy of everything the bank said.
    """
    body_excerpt = None
    if call.body is not None:
        try:
            body_excerpt = json.dumps(call.body, default=str)[:500]
        except (TypeError, ValueError):
            body_excerpt = "<unserialisable>"
    return {
        "capability": connector.capability,
        "mode": connector.mode,
        "connector_id": str(connector.id),
        "request_method": call.request_method,
        "request_url": call.request_url,
        "request_headers": call.redacted_headers,
        "idempotency_key": call.idempotency_key,
        "http_status": call.http_status,
        "ok": call.ok,
        "detail": call.detail,
        "latency_ms": call.latency_ms,
        "attempts": call.attempts,
        "response_excerpt": body_excerpt,
    }
