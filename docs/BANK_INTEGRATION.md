# Bank Integration Pack

One-page reference for First National Bank Ghana's systems integrating with the fraud API.

Conventions reference: `docs/API_CONVENTIONS.md`.

## What We Provide

- **API base URL**: Production URL (e.g. `https://api.bankai.example.com`) and optional sandbox.
- **API key**: The bank's key, issued (and rotated) by an owner in the admin console; used in every request via the `X-API-Key` header.
- **Single bank**: This platform serves First National Bank Ghana only. There is no onboarding; every fraud and care endpoint works on the bank's own data.

## What the Bank Sends (per transaction)

**Endpoint**: `POST /api/v1/fraud/score` (or `/api/v1/fraud/score/detail` for full breakdown).

**Headers**: `X-API-Key: <your_key>`, `Content-Type: application/json`.

**Body** (minimal): `transaction_id`, `account_id`, `amount`, `currency`, `timestamp`. Optional: `merchant_category`, `location` (country code), `device_id`, `ip_address`, `channel`, `counterparty_ref` (who is being paid — strongly recommended for transfers).

**`timestamp`** must be the authorisation time, within 15 minutes behind and 2 minutes ahead of our clock. Anything else is refused with `422`, never guessed. Historical transactions go through the training upload, not `/score`.

We use this to compute velocity, device/location novelty, and (when available) fingerprint and network features.

## Response and Behaviour

- **Response**: JSON with `decision` (`APPROVE` / `LIMITED_APPROVAL` / `REQUEST_OTP` / `SOFT_DECLINE` / `MANUAL_REVIEW` / `BLOCK`), `proceed` (boolean), `fraud_score` (0.0–1.0), `reasons` (human-readable reasons), and optional score breakdown fields for `/score/detail`.
- **Integrate on `proceed`, not on `decision`.** `proceed` is `true` only for `APPROVE` and `LIMITED_APPROVAL`. A gateway that lists the decisions that *stop* a payment lets through anything it did not list — `MANUAL_REVIEW`, an empty value, or a decision type added later. Completing a payment only when `proceed` is `true` fails safe.
- **Outcomes**:
  - **APPROVE**: Proceed.
  - **LIMITED_APPROVAL**: Proceed with tighter controls/limits.
  - **REQUEST_OTP**: Step-up verification required.
  - **SOFT_DECLINE**: Decline now, allow retry with stronger authentication.
  - **MANUAL_REVIEW**: Hold for an analyst. The customer cannot release it.
  - **BLOCK**: Hard block.
- Thresholds (block vs OTP vs approve) are configurable per tenant (see below).

## Who Sets Thresholds and Rules

- **Per-tenant policy**: Block threshold, OTP threshold, model/ISO/rule/network weights, and shadow mode are set via the **Admin API** for each tenant (`GET/PATCH /api/v1/admin/tenants/{tenant_id}/fraud-policy`). Typically used by platform ops or the bank’s integration owner.
- **Admin auth for these endpoints**: `Authorization: Bearer <platform_jwt>` (legacy `X-Admin-Token` only if explicitly enabled).
- **Rules**: Global rules (e.g. velocity, new device + amount, high-risk country, fingerprint velocity, device ring) are seeded by the platform. Tenant-specific rules can be added in the `fraud_rules` table with that tenant’s ID. Rule conditions use the same feature names as the engine (e.g. `txn_count_1h`, `amount_threshold`, `suspicious_countries`).

## Optional: Outcomes and Retraining

- **Fraud outcomes**: Analysts or chargeback data can be recorded in `fraud_outcomes` (e.g. CONFIRMED_FRAUD, FALSE_POSITIVE) to improve future models.
- **Retraining**: Use training-upload workflows:
  - `POST /api/v1/admin/training/upload`
  - `POST /api/v1/admin/training/fraud/trigger` (with the upload id)
  - Legacy `POST /api/v1/admin/trigger-fraud-train` exists for compatibility.

## Dashboard

The Fraud dashboard is scoped to the bank whose API key is used. When you paste your key in the UI, the header shows “Viewing data for key: ***xxxx” (last 4 characters) so it is clear which tenant’s data you are viewing.

## Integration Security Requirements

The model only sees what your systems send it. An attacker who can change those inputs, or who can reach your ledger without passing through the fraud check, defeats the model without touching it. Each requirement below closes a hole found in a security review (December 2026), and each matches how November 2026's attacks actually worked: stolen logins, breached suppliers, and transfers that looked authorised.

| # | Requirement | Why |
|---|---|---|
| 1 | **The ledger must only move money for calls that passed the fraud check.** Ledger "complete payment / transfer" endpoints must require service authentication (mTLS or a secret only the gateway holds), and must not be reachable from the internet. | In the Crédit Mutuel Arkéa incident (Nov 2026) attackers reached the bank's own transfer path through a supplier platform and moved money out. A ledger that will move money for anyone who can reach it makes the fraud model optional. |
| 2 | **The gateway must authenticate the customer and check they own the source account** before scoring. Never take `account_id` / `from_account_id` from the request body on trust. | Otherwise anyone can try payments out of anyone's account. |
| 3 | **Complete a payment only when `proceed` is `true`.** Treat any other response, a timeout, or an error as "do not pay" (fail closed). | See *Response and Behaviour*. |
| 4 | **Service credentials must be mandatory.** A service that starts without its secret must refuse to start, not run open with a warning. | A forgotten environment variable silently becomes an open endpoint. |
| 5 | **Send the real client IP.** Take it from the TCP connection, or from `X-Forwarded-For` only when the request came through your own proxy. Never accept an IP the client app supplies. | A client-chosen IP switches off IP-ring and network features. |
| 6 | **Location and device must be server-derived or attested.** Derive `location` from your edge's IP geolocation, not a field the user can edit. Bind `device_id` to the customer server-side (issue a device key at first sign-in, store it in the phone's secure storage, and send your server-side device record id), and use App Attest / Play Integrity where you can. | A phished login plus the victim's device id and home country removes the "new device" and "new location" signals, which are the main defence against stolen credentials. |
| 7 | **Store customer passwords with a slow hash** (bcrypt, scrypt or Argon2) and compare in constant time. | Plain-text passwords turn one database leak into every account. |
| 8 | **Restrict your API key to your networks.** Set an allowlist in the admin console (*Security & crisis → API key network allowlist*). Rotate the key at least yearly and immediately after any supplier incident. | A key leaked through a vendor is then useless from outside your network. |

## Crisis Controls (automatic)

The platform protects your customers on its own during an attack. You need three small integrations to get the full benefit.

**1. Account lockdown.** If the model sees a high-confidence takeover pattern (for example, a blocked payment from a new device in a new location), or the customer reports fraud, the account is locked automatically. Every payment from it then returns `BLOCK` with reason `ACCOUNT_LOCKED`. Customer-care chat stays open so the real customer can still reach you.

- `POST /api/v1/fraud/accounts/lock` with `{ "account_id", "reason" }`: lock an account you believe is compromised.
- `POST /api/v1/fraud/accounts/release` with `{ "account_id", "verification_method" }`: call this **after** you have re-verified the customer (branch ID check, video KYC, biometric re-binding). The account then enters a 72-hour cooldown. During it, payments from a new device, to a new payee, from a new location or above the cap need an OTP.

**2. Bank-wide emergency level (the "detach").** A detector runs every five minutes over live scoring. It measures five signals against your own 7-day baseline: share of payments flagged, accounts hit from new devices, many senders paying one payee, auto-locked accounts, and customer fraud reports.

| Level | When | Effect |
|---|---|---|
| `NORMAL` | Default | Payments scored as usual. |
| `HEIGHTENED` | Two signals have agreed across two consecutive checks | Payments from a new device, to a new payee, from a new place or above the cap need an OTP. Everyone else is unaffected. |
| `LOCKDOWN` | Three signals including severe takeover breadth have agreed across two checks, after `HEIGHTENED` has held for 15 minutes | All payments `BLOCK` with `PROTECTIVE_LOCKDOWN`. Customer app sessions on this platform get `503 PROTECTIVE_LOCKDOWN`. |

Built not to interrupt you when nothing is wrong:
- One spike never moves the level, and there is no jump from `NORMAL` straight to `LOCKDOWN`.
- Levels fall back automatically after a sustained calm period.
- An automatic `LOCKDOWN` is time-boxed to 4 hours and pages your team.
- You can run the automatic controls in **observe-only** mode first: everything is logged, nothing is enforced. Use it to calibrate before going live.

**3. Check protection status.** Poll `GET /api/v1/fraud/protection-status` (optionally with `?account_id=`) from your gateway, and on app launch or resume.

- `app_access: "suspended"`: stop payment initiation and show a protective-maintenance screen.
- `"step_up"`: stay open, expect more OTP challenges.
- `"normal"`: carry on.

The answer may be cached for `cache_seconds`.

## Console Safeguards

- **Two-person rule.** Any change that weakens protection is filed for a second person, who must be signed in with two-factor and must not be the requester. The request expires after 24 hours if nobody approves it. This covers switching scoring off, raising thresholds or caps, removing suspicious countries, reweighting the model, lowering an emergency level, observe-only mode, and widening the API allowlist. Changes that add protection take effect immediately.
- **Break-glass.** One person may put the model into shadow mode if it misbehaves. It expires after 2 hours and pages the critical channel.
- **Admin sign-in.**
  - Five failed attempts lock the account for 15 minutes.
  - Two-factor (TOTP) can be turned on under *Security & crisis*.
  - Changing a password, or *Sign out of every device*, ends every existing session.
