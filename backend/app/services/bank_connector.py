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


def _render_json(node: Any, values: dict[str, str]) -> Any:
    """Substitute placeholders through a JSON body, preserving non-string types."""
    if isinstance(node, str):
        return render_template(node, values, url_encode=False)
    if isinstance(node, dict):
        return {k: _render_json(v, values) for k, v in node.items()}
    if isinstance(node, list):
        return [_render_json(v, values) for v in node]
    return node


def _auth_headers(connector: TenantActionConnector) -> dict[str, str]:
    auth_type = (connector.auth_type or AUTH_NONE).lower()
    if auth_type == AUTH_NONE:
        return {}
    env_name = (connector.secret_env or "").strip()
    if not env_name:
        raise ConnectorMisconfigured(f"auth_type '{auth_type}' requires secret_env to be set")
    secret = os.getenv(env_name, "")
    if not secret:
        # Distinguished from "no auth configured": the operator intended a credential and it
        # is absent from this environment, which is a deployment fault worth surfacing.
        raise ConnectorMisconfigured(f"environment variable {env_name} is empty or unset")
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


async def execute(
    connector: TenantActionConnector,
    values: dict[str, str],
    *,
    idempotency_key: str,
) -> ConnectorCall:
    """Perform the configured request. Never raises for a transport or HTTP failure."""
    import httpx

    try:
        url = render_template(connector.url_template, values, url_encode=True)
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

            call.detail = f"bank returned HTTP {resp.status_code}"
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
