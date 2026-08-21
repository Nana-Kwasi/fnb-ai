"""Regenerate the API contract a bank integrates against: OpenAPI spec + Postman collection.

Run this whenever the public surface changes. The previous `docs/openapi.yaml` was written by
hand, drifted to 46 lines covering a handful of endpoints, and by the time anyone looked it was
missing streaming chat, the connector APIs and more — so the document a bank would have
integrated against described a system that no longer existed. Hand-maintained API docs always
end up there; generating them from the app is the only version that stays true.

Only the routes in `main.PUBLISHED_ROUTES` are exported. Admin and platform endpoints are
deliberately absent: a bank's integration guide should not imply they are theirs to call.

Usage (from backend/):
  python scripts/export_api_contract.py
  python scripts/export_api_contract.py --base-url https://sandbox.api.example.com
"""
import argparse
import json
import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
os.chdir(BACKEND)

import yaml  # noqa: E402

DOCS = BACKEND.parent / "docs"

# Realistic bodies, so a bank can press Send and get a real answer rather than fill in blanks.
# Keyed by (method, path).
EXAMPLE_BODIES: dict[tuple[str, str], dict] = {
    ("POST", "/api/v1/fraud/score"): {
        "transaction_id": "TXN-{{$guid}}",
        "account_id": "{{account_id}}",
        "amount": 250.0,
        "currency": "GHS",
        "timestamp": "{{$isoTimestamp}}",
        "mcc": "5541",
        "merchant_name": "SHELL GHANA",
        "merchant_id": "SHELL-ACC-11",
        "channel": "POS",
        "location": "GH",
        "device_id": "device-abc-123",
        "ip_address": "102.176.10.4",
    },
    ("POST", "/api/v1/fraud/score/detail"): {
        "transaction_id": "TXN-{{$guid}}",
        "account_id": "{{account_id}}",
        "amount": 4800.0,
        "currency": "GHS",
        "timestamp": "{{$isoTimestamp}}",
        "mcc": "6011",
        "merchant_name": "ATM WITHDRAWAL",
        "channel": "ATM",
        "location": "GH",
        "device_id": "device-unknown-999",
    },
    ("POST", "/api/v1/fraud/outcome"): {
        "transaction_id": "TXN-0000000001",
        "classification": "CONFIRMED_FRAUD",
        "source": "chargeback",
        "notes": "Customer disputed; card-not-present.",
    },
    ("POST", "/api/v1/fraud/device-check"): {
        "account_id": "{{account_id}}",
        "device_id": "device-abc-123",
        "ip_address": "102.176.10.4",
    },
    ("POST", "/api/v1/care/chat"): {
        "session_id": "sess-{{$guid}}",
        "customer_id": "{{account_id}}",
        "message": "What's my balance?",
        "channel": "mobile_app",
    },
    ("POST", "/api/v1/care/chat/stream"): {
        "session_id": "sess-{{$guid}}",
        "customer_id": "{{account_id}}",
        "message": "How much did I spend on fuel this month?",
        "channel": "mobile_app",
    },
}

# Which auth each route needs. Care endpoints are the awkward ones for an integrator: they
# need BOTH the tenant key and an end-user token, and the usual first failure is sending only
# the key, so the collection is explicit about it.
CARE_PREFIX = "/api/v1/care"

# Reachable without a key. Declaring health as authenticated would send integrators hunting for
# credentials on the one call they should use to check connectivity before they have any.
UNAUTHENTICATED_PATHS = {"/api/v1/health"}


def build_openapi(base_url: str | None) -> dict:
    from app.main import app

    spec = app.openapi()
    spec["info"]["description"] = (
        "White-label fraud detection and customer care API.\n\n"
        "**Authentication**\n"
        "- All endpoints: `X-API-Key: <your bank's key>` — issued at onboarding, scopes every "
        "request to your tenant.\n"
        "- `/api/v1/care/*` additionally requires `Authorization: Bearer <end-user token>` — a "
        "short-lived JWT your channel mints for the signed-in customer. The customer is taken "
        "from that token, never from the request body.\n\n"
        "**Tenant isolation** is enforced in the database (PostgreSQL row-level security), not "
        "only in application code: with no tenant context bound, queries return zero rows.\n\n"
        "**Idempotency** — `POST /fraud/score` treats `transaction_id` as the natural key. "
        "Replaying the same id with the same payload returns the original decision; the same "
        "id with a different payload returns 409."
    )
    if base_url:
        spec["servers"] = [{"url": base_url, "description": "Sandbox"}]
    # Declare the two schemes explicitly so generated clients get the headers right.
    spec.setdefault("components", {}).setdefault("securitySchemes", {}).update(
        {
            "TenantApiKey": {
                "type": "apiKey",
                "in": "header",
                "name": "X-API-Key",
                "description": "Per-bank key issued at onboarding.",
            },
            "EndUserToken": {
                "type": "http",
                "scheme": "bearer",
                "bearerFormat": "JWT",
                "description": "Short-lived token for the signed-in customer. Care endpoints only.",
            },
        }
    )
    for path, ops in spec.get("paths", {}).items():
        for method, op in ops.items():
            if method not in ("get", "post", "patch", "put", "delete"):
                continue
            if path in UNAUTHENTICATED_PATHS:
                op["security"] = []
            elif path.startswith(CARE_PREFIX):
                op["security"] = [{"TenantApiKey": [], "EndUserToken": []}]
            else:
                op["security"] = [{"TenantApiKey": []}]
    return spec


def build_postman(spec: dict, base_url: str) -> dict:
    items = []
    for path in sorted(spec.get("paths", {})):
        for method, op in spec["paths"][path].items():
            if method not in ("get", "post", "patch", "put", "delete"):
                continue
            m = method.upper()
            headers = [] if path in UNAUTHENTICATED_PATHS else [{"key": "X-API-Key", "value": "{{api_key}}"}]
            if path.startswith(CARE_PREFIX):
                headers.append({"key": "Authorization", "value": "Bearer {{care_token}}"})
            body = EXAMPLE_BODIES.get((m, path))
            if body is not None:
                headers.append({"key": "Content-Type", "value": "application/json"})
            req = {
                "method": m,
                "header": headers,
                "url": {
                    "raw": "{{base_url}}" + path,
                    "host": ["{{base_url}}"],
                    "path": [p for p in path.strip("/").split("/") if p],
                },
                "description": op.get("description") or op.get("summary") or "",
            }
            if body is not None:
                req["body"] = {
                    "mode": "raw",
                    "raw": json.dumps(body, indent=2),
                    "options": {"raw": {"language": "json"}},
                }
            items.append({"name": f"{m} {path}", "request": req})

    return {
        "info": {
            "name": "BankAI — Fraud & Care API (sandbox)",
            "description": (
                "Bank-facing API.\n\n"
                "Set three collection variables before you start:\n"
                "  base_url    — sandbox URL we provide\n"
                "  api_key     — your bank's API key, issued at onboarding\n"
                "  care_token  — end-user JWT for the signed-in customer (care endpoints only)\n"
                "  account_id  — a customer account reference in your sandbox tenant\n\n"
                "Start with GET /api/v1/health (no auth), then POST /api/v1/fraud/score."
            ),
            "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json",
        },
        "variable": [
            {"key": "base_url", "value": base_url},
            {"key": "api_key", "value": "REPLACE_WITH_YOUR_KEY"},
            {"key": "care_token", "value": "REPLACE_WITH_END_USER_JWT"},
            {"key": "account_id", "value": "REPLACE_WITH_ACCOUNT_ID"},
        ],
        "item": items,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="https://sandbox.api.bankai.example.com")
    args = ap.parse_args()

    spec = build_openapi(args.base_url)
    DOCS.mkdir(parents=True, exist_ok=True)

    openapi_path = DOCS / "openapi.yaml"
    openapi_path.write_text(
        "# GENERATED FILE — do not edit by hand.\n"
        "# Regenerate: cd backend && python scripts/export_api_contract.py\n"
        "# Hand-editing is how the previous version drifted to 46 stale lines.\n"
        + yaml.safe_dump(spec, sort_keys=False, allow_unicode=True, width=100),
        encoding="utf-8",
    )

    postman_path = DOCS / "BankAI.postman_collection.json"
    postman_path.write_text(
        json.dumps(build_postman(spec, args.base_url), indent=2) + "\n", encoding="utf-8"
    )

    paths = spec.get("paths", {})
    ops = sum(
        1
        for p in paths.values()
        for m in p
        if m in ("get", "post", "patch", "put", "delete")
    )
    print(f"openapi.yaml   -> {openapi_path.relative_to(BACKEND.parent)}  ({len(paths)} paths, {ops} operations)")
    print(f"postman        -> {postman_path.relative_to(BACKEND.parent)}")
    print("\npublished surface:")
    for p in sorted(paths):
        methods = ",".join(m.upper() for m in paths[p] if m in ("get", "post", "patch", "put", "delete"))
        auth = "none" if p in UNAUTHENTICATED_PATHS else ("key+user" if p.startswith(CARE_PREFIX) else "key")
        print(f"   {methods:12} {p:45} auth={auth}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
