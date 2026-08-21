import os
from pathlib import Path

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings

_BACKEND_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_ENV_FILE = _BACKEND_ROOT / ".env"
_PROD_ENV_FILE = _BACKEND_ROOT / ".env.production"


def _pick_env_file() -> Path:
    # Allows Render/containers to specify a different dotenv file when desired.
    env_file_override_raw = os.environ.get("ENV_FILE")
    env_file_override = (Path.cwd() / env_file_override_raw).resolve() if env_file_override_raw else None
    if env_file_override and env_file_override.exists():
        return env_file_override
    if _PROD_ENV_FILE.exists():
        return _PROD_ENV_FILE
    return _DEFAULT_ENV_FILE


_ENV_FILE = _pick_env_file()

# Export the dotenv into os.environ as well. Pydantic's ``env_file`` only feeds the
# Settings model, but several integrations read the process environment directly
# (boto3/R2 via AWS_ENDPOINT_URL in artifact_store.py, the Cloudinary SDK via
# CLOUDINARY_URL). On PaaS hosts those are real process env vars; running from a
# dotenv locally they would otherwise be invisible and the integrations would
# silently no-op. ``override=False`` keeps real env vars authoritative.
if _ENV_FILE.exists():
    from dotenv import load_dotenv

    load_dotenv(_ENV_FILE, override=False)


class Settings(BaseSettings):
    app_name: str = "BankAI Platform"
    release_version: str = "1.0.5"
    debug: bool = False
    # Set to "production" in deployed environments; used with enforce_production_hardening.
    environment: str = "development"
    # baseline|hardened|strict_compliance for policy-profile checks and readiness reporting.
    production_policy_profile: str = "baseline"
    enforce_production_hardening: bool = False
    production_require_alert_webhook: bool = False
    production_require_read_replica: bool = False
    production_require_analytics_warehouse: bool = False

    database_url: str = "sqlite+aiosqlite:///./bankai.db"
    # Owner/DDL connection for schema migrations and offline jobs (training, seeding)
    # that read across every tenant. Runtime request handling must NOT use this: it is
    # the schema owner, so row-level security does not constrain it. Falls back to
    # database_url when unset, which is correct for SQLite and for dev setups that have
    # not split the roles yet.
    admin_database_url: str = ""
    redis_url: str = "redis://localhost:6379"
    secret_key: str = "change-me-in-production"
    model_path: str = "/models/Phi-3-mini-4k-instruct-q4.gguf"
    care_jwt_secret: str = "dev-care-secret-change-me"
    strict_model_loading: bool = True
    allow_heuristic_fallback: bool = False

    # --- Care LLM (Mistral) -------------------------------------------------
    # Provider-agnostic so the same code runs local GGUF on a dev Mac and a GPU-backed
    # server (vLLM / any OpenAI-compatible endpoint) or hosted API in production, by
    # config alone. See app/services/care_llm_client.py.
    #   care_llm_provider: "local" (llama.cpp GGUF) | "openai" (OpenAI-compatible HTTP)
    #   care_llm_enabled:  master switch; when false the deterministic engine is used
    #                      exactly as before (safe default until a backend is provisioned).
    care_llm_provider: str = "local"
    care_llm_enabled: bool = False
    care_llm_model: str = "mistral-7b-instruct-v0.2.Q4_K_M.gguf"
    # local (llama.cpp) tuning. -1 offloads all layers to GPU (Metal/CUDA); 0 = CPU only
    # and is ~100x slower for a 7B model, so a GPU is required for production latency.
    care_llm_n_gpu_layers: int = -1
    care_llm_n_ctx: int = 2048
    care_llm_n_threads: int = 6
    # openai-compatible backend (DeepInfra, vLLM, Together, Groq, Mistral La Plateforme, ...)
    # DeepInfra runs the same Mistral weights on a datacentre GPU:
    #   CARE_LLM_PROVIDER=openai
    #   CARE_LLM_BASE_URL=https://api.deepinfra.com/v1/openai
    #   CARE_LLM_MODEL=mistralai/Mistral-7B-Instruct-v0.2   (hosted id, not a .gguf filename)
    care_llm_base_url: str = ""
    care_llm_api_key: str = ""
    # Reaching a hosted endpoint either works quickly or is broken, so connecting is bounded
    # far tighter than generating: a dead host must fall back to the deterministic engine in
    # seconds, while a legitimate 320-token reply is allowed the full timeout below.
    care_llm_connect_timeout_seconds: float = 5.0
    # Pause before the single retry of a transient 429/5xx. Long enough to clear a burst,
    # short enough that a customer waiting on the reply does not notice it happened.
    care_llm_retry_backoff_seconds: float = 0.6
    # Rephrase deterministic replies through the LLM. Off by default: when the engine
    # matched an intent or answered from a DB lookup, the curated wording is already
    # correct, and rewording it costs a full generation (seconds) for no new information.
    # The LLM then only authors replies the deterministic engine could not resolve.
    care_humanize_replies: bool = False
    # Ask the LLM which intent a message belongs to, but only once phrase matching and the
    # classifier have both already failed — the turn that would otherwise become "Did you
    # mean one of these?". It picks an intent *label* from the configured list and the
    # curated answer for that intent is then sent verbatim, so the model chooses a route and
    # never writes a banking reply.
    #
    # What it buys: phrasings nobody wrote into the sheet. "someone took money from my
    # account" and "my money is missing" both landed on TRANSACTION_HISTORY — a fraud report
    # answered with a statement — because they share ordinary words with it and none of the
    # distinctive ones FRAUD_DISPUTE was given.
    #
    # Costs a generation (seconds) on the roughly one message in ten that reaches it, so it
    # is a deliberate trade rather than a default. Turning it off restores the previous
    # behaviour exactly.
    care_llm_intent_router_enabled: bool = False
    # Generation bounds shared by all providers.
    care_llm_max_tokens: int = 320
    care_llm_temperature: float = 0.2
    care_llm_timeout_seconds: float = 30.0

    rate_limit_per_minute: int = 1000
    api_key_header: str = "X-API-Key"
    tenant_header: str = "X-Tenant-ID"
    admin_write_token: str = ""
    admin_legacy_token_auth: bool = True
    auth_provider: str = "local"
    oidc_jwks_url: str = ""
    oidc_issuer: str = ""
    oidc_audience: str = ""
    saml_expected_issuer: str = ""
    saml_expected_audience: str = ""
    platform_jwt_expire_minutes: int = 720
    platform_bootstrap_owner_email: str = ""
    platform_bootstrap_owner_password: str = ""
    report_artifact_retention_days: int = 30
    strict_mapper_enforcement: bool = False
    # When True, tenant-scoped training uploads require an active TenantMapper for that model_type.
    strict_training_governance: bool = False
    allow_model_fallback: bool = True
    model_fallback_allowlist_tenants: str = ""
    auto_rollback_enabled: bool = False
    # Comma-separated: fraud, care (care uses InferenceTrace escalation rate).
    auto_rollback_model_types: str = "fraud"
    auto_rollback_window_hours: int = 24
    auto_rollback_min_scored: int = 300
    auto_rollback_max_block_rate: float = 0.6
    auto_rollback_max_alert_rate: float = 0.5
    auto_rollback_care_max_escalation_rate: float = 0.45
    shadow_scoring_enabled: bool = False
    auto_promotion_enabled: bool = False
    auto_promotion_window_hours: int = 24
    auto_promotion_min_compared: int = 300
    auto_promotion_max_block_rate_delta: float = 0.02
    auto_promotion_max_otp_rate_delta: float = 0.03
    # Tighter production tuning: start at 0.20 when enabling auto_promotion in prod.
    auto_promotion_max_disagree_rate: float = 0.20
    auto_promotion_cooldown_hours: int = 24
    auto_promotion_candidate_min_age_hours: int = 6
    auto_promotion_min_labeled: int = 100
    auto_promotion_min_precision_delta: float = -0.01
    auto_cutover_enabled: bool = False
    # Production: run dry_run=true until batch gate burn-down is green, then false.
    auto_cutover_dry_run: bool = True
    auto_cutover_require_no_prior_execution: bool = True
    auto_cutover_model_types: str = "fraud,care"
    # Optional. Expo accepts unauthenticated pushes for most projects; a token is only
    # needed once a project enables enhanced security. Absent means "send without one".
    expo_access_token: str = ""
    alert_webhook_url: str = ""
    alert_webhook_timeout_seconds: int = 5
    warehouse_isolation_verification_enabled: bool = False
    # When True, missing/bad local training_uploads layout fails the isolation check (stricter data-plane).
    warehouse_isolation_require_local_training_layout: bool = False
    warehouse_isolation_required_tables: str = "fraud_scores,fraud_alerts,fraud_outcomes,inference_trace,model_registry,tenant_mappers,model_kpi_snapshots,training_uploads"
    read_replica_database_url: str = ""
    read_replica_table_schema: str = "public"
    artifact_allowed_schemes: str = "file,s3"
    artifact_s3_allowed_buckets: str = ""
    artifact_cache_ttl_seconds: int = 900
    artifact_cache_max_files: int = 5000
    artifact_cache_max_bytes: int = 2147483648
    artifact_s3_max_retries: int = 4
    artifact_s3_retry_base_ms: int = 200
    tenant_data_retention_days: int = 365
    tenant_anonymization_enabled: bool = False
    canary_rollout_enabled: bool = False
    canary_default_percent: float = 0.0
    canary_auto_stop_enabled: bool = False
    canary_auto_stop_window_hours: int = 6
    canary_auto_stop_min_compared: int = 200
    canary_auto_stop_max_disagree_rate: float = 0.25
    analytics_warehouse_url: str = ""
    analytics_warehouse_schema: str = "public"
    analytics_warehouse_required_tables: str = ""
    data_plane_s3_bucket: str = ""
    data_plane_s3_prefix_template: str = ""
    data_plane_s3_require_objects: bool = False
    calibration_activation_requires_validation: bool = False
    calibration_activation_min_accuracy: float = 0.0
    calibration_activation_min_auc: float | None = None
    model_kpi_snapshot_max_stale_hours: int = 12
    paging_webhook_url: str = ""
    # Phase 3: periodic job logs eligible tenants (audit + optional alert); does not train automatically.
    auto_tenant_finetune_scout_enabled: bool = False
    auto_tenant_finetune_scout_min_rows: int = 800
    # Web service startup controls (Render port-scan safety).
    # Set RUN_SCHEDULER_JOBS=false on web instances if scheduler startup delays port binding.
    run_scheduler_jobs: bool = True
    # Set PRELOAD_FRAUD_MODELS_ON_STARTUP=false to avoid heavy model preload during boot.
    preload_fraud_models_on_startup: bool = True
    # Load the knowledge-base sentence encoder during startup, before the app serves traffic,
    # so the first customer chat turn does not pay the ~8s cold load (measured as 8.5s of an
    # 8.9s turn). Only attempted when a tenant actually has knowledge chunks.
    #
    # Off by default, because the cost is not just boot time. The encoder is a torch model
    # loading alongside a resident 4.4GB care LLM: on a memory-constrained host that load can
    # stall — observed starving indefinitely on an 8GB dev machine already running other
    # workers, with the port never binding. A slow first turn degrades; a boot that never
    # finishes does not.
    #
    # Turn this on where RAM is comfortable and first-turn latency matters. Leave it off on
    # small or port-scan-sensitive hosts (Render), and on any box also serving the local LLM.
    preload_care_encoder_on_startup: bool = False

    # When false, OpenAPI /docs and /redoc are disabled (recommended for public production APIs).
    expose_openapi: bool = True

    # ── Observability ──────────────────────────────────────────────────────────
    sentry_dsn: str = ""
    log_level: str = "INFO"
    # Set to "false" to disable the /metrics Prometheus endpoint
    prometheus_metrics_enabled: bool = True
    # Share of live payments that are actually fraudulent, used to translate cost-based
    # probability cutoffs into the space the model's score lives in. The model is trained on
    # enriched data (~14% fraud among adjudicated rows) because a realistic base rate leaves
    # too few positives to learn from, so its calibrated probability is not on the same scale
    # as a cutoff derived from real-world expected cost.
    #
    # 0.001 (10 basis points) is a planning default, chosen to sit between the two published
    # anchors rather than invented:
    #
    #   * Card fraud losses run about 6.5bps of transaction *value* — the Nilson Report put
    #     2023 at 6.58 cents per $100, and 2024's $33.41bn against $51.92tn of volume works
    #     out at roughly 6.4bps.
    #   * Visa's Acquirer Monitoring Program treats a portfolio as "Above Standard" at 50bps
    #     and "Excessive" at 70bps of settled transactions by *count* (fraud plus disputes),
    #     with individual merchants tolerated to 150bps.
    #
    # Value-based and count-based rates are not interchangeable — fraudulent payments skew
    # larger than genuine ones, so the count rate for a healthy retail book usually sits below
    # the value rate. 10bps is deliberately a little conservative: it is above the pure
    # fraud-by-value figure and well inside the VAMP acquirer standard.
    #
    # Replace it with the bank's own measured rate as soon as a pilot produces one. Every
    # expected-cost threshold derives from this number, so a portfolio that genuinely runs at
    # 3bps and is scored as though it runs at 10 will decline more good customers than the
    # arithmetic intends. 0 disables the translation entirely.
    fraud_deployment_prior: float = 0.001
    # Reject inference: include blocked transactions with pseudo-labels in retraining
    reject_inference_enabled: bool = True
    reject_inference_fraud_threshold: float = 0.80
    reject_inference_legit_threshold: float = 0.40
    # Graph features: compute graph-based account risk during feature engineering.
    # GNN_EMBEDDINGS_ENABLED is still accepted so existing deployments keep working.
    graph_features_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("GRAPH_FEATURES_ENABLED", "GNN_EMBEDDINGS_ENABLED"),
    )
    # Behavioral biometrics: accept biometric signals from mobile SDK
    biometrics_enabled: bool = True

    # ── Cloudinary (optional file storage) ─────────────────────────────────────
    # Prefer setting CLOUDINARY_URL in the environment.
    cloudinary_url: str = ""
    cloudinary_uploads_enabled: bool = True
    cloudinary_folder_prefix: str = "bankai"
    # If true, report/statements are uploaded to Cloudinary and download endpoints redirect.
    cloudinary_store_reports: bool = True
    # If true, the Care statement.pdf endpoint uploads to Cloudinary (raw) and redirects.
    cloudinary_store_statements: bool = True
    # Upload delivery type: "upload" (public) or "private" (requires signed URLs).
    cloudinary_delivery_type: str = "private"

    # End-user uploads (Care) quotas + limits
    care_uploads_enabled: bool = True
    care_upload_max_bytes: int = 8 * 1024 * 1024  # 8MB per file
    care_upload_max_files_per_day: int = 20  # per (tenant, customer) per UTC day
    care_upload_max_bytes_per_day: int = 40 * 1024 * 1024  # 40MB per day per (tenant, customer)
    care_upload_download_token_ttl_seconds: int = 300  # 5 minutes

    # Optional malware scan hook (best-effort)
    malware_scan_webhook_url: str = ""
    malware_scan_timeout_seconds: int = 6
    malware_scan_require_clean: bool = False

    @field_validator("calibration_activation_min_auc", mode="before")
    @classmethod
    def _empty_optional_float(cls, v):
        if v is None or v == "":
            return None
        return v

    class Config:
        env_file = _ENV_FILE
        env_file_encoding = "utf-8"
        # Infra-only keys live in the same dotenv (AWS_*, CLOUDINARY_*, PYTHON_VERSION)
        # and are consumed from os.environ by their SDKs rather than as Settings
        # fields. Without this, loading them from a file raises extra_forbidden.
        extra = "ignore"


settings = Settings()
