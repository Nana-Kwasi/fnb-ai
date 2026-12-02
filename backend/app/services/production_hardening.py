"""Startup validation when ENVIRONMENT=production and ENFORCE_PRODUCTION_HARDENING=true."""

from __future__ import annotations

from app.config import Settings


def _is_truthy(val: str | None) -> bool:
    return (val or "").strip().lower() in {"1", "true", "yes", "on"}


def collect_policy_profile_violations(s: Settings) -> list[str]:
    """
    Validate the configured production hardening profile.

    Profiles:
    - baseline: minimal safe production settings
    - hardened: baseline + operational safety controls
    - strict_compliance: hardened + stricter governance/read patterns
    """
    profile = (getattr(s, "production_policy_profile", "baseline") or "baseline").strip().lower()
    if profile not in {"baseline", "hardened", "strict_compliance"}:
        return [f"Invalid PRODUCTION_POLICY_PROFILE '{profile}'. Use baseline|hardened|strict_compliance."]

    bad: list[str] = []
    sk = (s.secret_key or "").strip()
    if not sk or sk == "change-me-in-production":
        bad.append("SECRET_KEY must be set to a non-default value")
    if s.debug:
        bad.append("DEBUG must be false in production")

    if profile in {"hardened", "strict_compliance"}:
        if not s.strict_mapper_enforcement:
            bad.append("STRICT_MAPPER_ENFORCEMENT must be true for hardened/strict_compliance profiles")
        if not s.strict_training_governance:
            bad.append("STRICT_TRAINING_GOVERNANCE must be true for hardened/strict_compliance profiles")
        if s.allow_model_fallback and not (s.model_fallback_allowlist_tenants or "").strip():
            bad.append("ALLOW_MODEL_FALLBACK should be false (or use explicit MODEL_FALLBACK_ALLOWLIST_TENANTS)")
        if not (s.alert_webhook_url or "").strip():
            bad.append("ALERT_WEBHOOK_URL should be configured for hardened/strict_compliance profiles")

    if profile == "strict_compliance":
        if not (s.read_replica_database_url or "").strip():
            bad.append("READ_REPLICA_DATABASE_URL should be configured for strict_compliance profile")
        if not s.warehouse_isolation_verification_enabled:
            bad.append("WAREHOUSE_ISOLATION_VERIFICATION_ENABLED should be true for strict_compliance profile")
        if not _is_truthy(str(getattr(s, "enforce_production_hardening", ""))):
            bad.append("ENFORCE_PRODUCTION_HARDENING should be true for strict_compliance profile")

    return bad


#: Secrets that ship with a working placeholder value. A missing environment variable leaves the
#: placeholder in place, the service starts, and nothing looks wrong — which is the failure mode
#: this whole module exists to prevent. Each entry is (settings attribute, env var name, the
#: placeholder to refuse).
_PLACEHOLDER_SECRETS = (
    ("secret_key", "SECRET_KEY", "change-me-in-production"),
    ("care_jwt_secret", "CARE_JWT_SECRET", "dev-care-secret-change-me"),
)


def collect_secret_violations(s: Settings) -> list[str]:
    """Secrets that are absent, or still the value the repository ships.

    Separated from the profile checks because these are not a matter of policy. A service
    signing tokens with "dev-care-secret-change-me" is not running a weaker profile; it is
    running with a signing key that is printed in the source code.
    """
    import os

    bad: list[str] = []
    for attr, env_name, placeholder in _PLACEHOLDER_SECRETS:
        value = (getattr(s, attr, "") or "").strip()
        if not value:
            bad.append(f"{env_name} must be set")
        elif value == placeholder:
            bad.append(f"{env_name} is still the placeholder shipped in the repository")

    # The shared secret the platform presents to core banking. Unset means the ledger's
    # service routes — balance, profile, transactions, card block — answer anyone who can
    # reach the port.
    if not (os.getenv("CORE_BANKING_SERVICE_KEY", "") or "").strip():
        bad.append(
            "CORE_BANKING_SERVICE_KEY must be set: without it the core banking service routes "
            "are unauthenticated"
        )

    # Connector credentials are encrypted at rest with this key; it falls back to SECRET_KEY,
    # which is acceptable, but not when SECRET_KEY is itself unset.
    if not (getattr(s, "connector_secret_key", "") or getattr(s, "secret_key", "") or "").strip():
        bad.append("CONNECTOR_SECRET_KEY (or SECRET_KEY) must be set to encrypt stored connector credentials")

    return bad


def collect_production_violations(s: Settings) -> list[str]:
    env = (s.environment or "").strip().lower()
    if env != "production":
        return []
    if not s.enforce_production_hardening:
        return []

    bad: list[str] = []
    if not s.strict_mapper_enforcement:
        bad.append("STRICT_MAPPER_ENFORCEMENT must be true in production when ENFORCE_PRODUCTION_HARDENING=true")
    if not s.strict_training_governance:
        bad.append("STRICT_TRAINING_GOVERNANCE must be true in production when ENFORCE_PRODUCTION_HARDENING=true")
    if s.allow_model_fallback and not (s.model_fallback_allowlist_tenants or "").strip():
        bad.append(
            "ALLOW_MODEL_FALLBACK should be false in production unless MODEL_FALLBACK_ALLOWLIST_TENANTS is an explicit break-glass allowlist"
        )
    bad.extend(collect_secret_violations(s))
    if s.debug:
        bad.append("DEBUG must be false in production")
    if s.admin_legacy_token_auth:
        bad.append("ADMIN_LEGACY_TOKEN_AUTH should be false in production (break-glass only with process)")
    if not s.warehouse_isolation_verification_enabled:
        bad.append("WAREHOUSE_ISOLATION_VERIFICATION_ENABLED should be true in production")
    if s.production_require_alert_webhook and not (s.alert_webhook_url or "").strip():
        bad.append("ALERT_WEBHOOK_URL required when PRODUCTION_REQUIRE_ALERT_WEBHOOK=true")
    if s.production_require_read_replica and not (s.read_replica_database_url or "").strip():
        bad.append("READ_REPLICA_DATABASE_URL required when PRODUCTION_REQUIRE_READ_REPLICA=true")
    if s.production_require_analytics_warehouse and not (s.analytics_warehouse_url or "").strip():
        bad.append("ANALYTICS_WAREHOUSE_URL required when PRODUCTION_REQUIRE_ANALYTICS_WAREHOUSE=true")
    if s.calibration_activation_requires_validation and float(s.calibration_activation_min_accuracy) <= 0:
        bad.append("CALIBRATION_ACTIVATION_MIN_ACCURACY should be > 0 when CALIBRATION_ACTIVATION_REQUIRES_VALIDATION=true")
    bad.extend(collect_policy_profile_violations(s))
    return bad


def collect_signing_key_violations(s: Settings) -> list[str]:
    """Checked in production whether or not ENFORCE_PRODUCTION_HARDENING is on.

    The signing key is not a hardening option: a production process signing platform JWTs with
    an empty, placeholder or guessable key lets anyone mint an owner token.
    """
    env = (s.environment or "").strip().lower()
    if env != "production":
        return []
    sk = (s.secret_key or "").strip()
    if not sk or sk == "change-me-in-production":
        return ["SECRET_KEY must be set to a non-default value in production"]
    if len(sk) < 32:
        return ["SECRET_KEY must be at least 32 characters in production"]
    return []


def assert_production_hardening(s: Settings) -> None:
    key_violations = collect_signing_key_violations(s)
    if key_violations:
        raise RuntimeError("Production hardening failed:\n- " + "\n- ".join(key_violations))
    violations = collect_production_violations(s)
    if violations:
        msg = "Production hardening failed:\n- " + "\n- ".join(violations)
        raise RuntimeError(msg)
