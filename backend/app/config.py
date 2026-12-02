import os
from pathlib import Path

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings

_BACKEND_ROOT = Path(__file__).resolve().parent.parent
#: The value the repository ships. Never used to sign anything; see Settings._no_placeholder_signing_key.
_PLACEHOLDER_SECRET_KEY = "change-me-in-production"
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
    secret_key: str = _PLACEHOLDER_SECRET_KEY
    # How far a /fraud/score timestamp may sit from the server clock. Velocity windows are
    # measured back from it, so an unbounded caller-supplied time defeats velocity rules.
    fraud_timestamp_max_past_seconds: int = 900
    fraud_timestamp_max_future_seconds: int = 120
    # A customer's "yes, it was me" is held out of training this long, so a scam victim who
    # realises later can still dispute it before it teaches the model the scam is normal.
    fraud_customer_authorised_hold_days: int = 45
    # Comma-separated CIDRs of reverse proxies / load balancers in front of this API. Only
    # requests arriving from these may set the client address via X-Forwarded-For; anyone else
    # could put any address there and walk past a bank's API IP allowlist.
    trusted_proxy_cidrs: str = "127.0.0.1/32,::1/128"
    # Encrypts credentials stored on connector rows. Set this in any real deployment:
    # it can then be rotated without invalidating sessions. Blank falls back to
    # secret_key, which works immediately but ties the two together — see secret_box.
    connector_secret_key: str = ""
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

    # Where this API is reachable from the public internet, e.g. https://api.yourdomain.com
    #
    # Only used to build absolute URLs for things fetched by something outside the platform —
    # today that is the bank logo in a booking email, which Gmail requests anonymously from
    # its own servers. An email has no origin to resolve a relative path against, so without
    # this the logo is simply omitted and the template falls back to a lettermark rather than
    # rendering a broken image.
    public_base_url: str = ""
    care_llm_api_key: str = ""

    # ── Translation ────────────────────────────────────────────────────────────────────────
    #
    # A separate model from the care LLM, on the same endpoint and key. Separate because the two
    # jobs have opposite requirements: the care model is chosen for how it words a banking
    # answer, a translator is chosen for fidelity and speed and must not be creative at all.
    #
    # Mistral-Small-3.2-24B measured fastest of the candidates on DeepInfra (TTFT ~0.9s against
    # 1.2s for Llama-3.1-8B and 2.8s for Qwen2.5-72B) and preserved every reference code,
    # amount and currency in the test set. Being a French lab's model does no harm on FR/PT.
    # Questions about the reply just given ("which one is the closest?"). Mistral-7B, asked for one
    # sentence, copied the whole ATM list back; the 24B model follows the instruction. One short
    # call, only on a follow-up, on the same endpoint and key.
    care_followup_model: str = "mistralai/Mistral-Small-3.2-24B-Instruct-2506"
    care_translate_enabled: bool = True
    care_translate_model: str = "mistralai/Mistral-Small-3.2-24B-Instruct-2506"
    # Long enough for the longest thing the assistant sends. A transaction list runs past 1,100
    # characters and took over 20s to translate on a cold connection, which tripped the old
    # timeout and dropped a French customer back to an English list. Falling back to English is
    # the right failure, but it should be a real outage that causes it, not an ordinary long
    # reply.
    care_translate_timeout_seconds: float = 35.0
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
    # ── Voice ──────────────────────────────────────────────────────────────────────────────
    #
    # Speech in and out around the care engine, on the same DeepInfra endpoint and key as the
    # care LLM. Voice is a transport, not a second brain: the customer's words are transcribed
    # and sent through the exact chat path (consent gates, emergency flow, grounding), and the
    # reply that path wrote is what gets spoken. Nothing here decides anything.
    #
    # Measured from Accra on an LTE hotspot (2026-10-09): 1.7-2.4s per clip round trip for any
    # of the hosted recognisers, most of it network; Kokoro 2.4-3.4s per sentence.
    care_voice_enabled: bool = True
    # Whisper, not Voxtral. Voxtral (Mistral) heard short accented phrases better on the
    # customer's clips ("Home loan." where Whisper wrote "Homeloo"), but it is a chat model that
    # transcribes, and on an unclear clip it *answered* instead: the customer said "online" and
    # their bubble read "Hello! How can I assist you today? …", every time, with or without a
    # prompt. A recogniser that can invent the customer's words — including a "yes" they never
    # said — is not usable for banking. Whisper returned "" on the same clip.
    care_voice_stt_model: str = "openai/whisper-large-v3-turbo"
    care_voice_stt_fallback_model: str = "openai/whisper-large-v3-turbo"
    care_voice_tts_model: str = "hexgrad/Kokoro-82M"
    care_voice_tts_voice: str = "af_heart"
    care_voice_timeout_seconds: float = 20.0
    # A spoken question is seconds long; a minute is already a monologue. The cap bounds what
    # one request can spend and what one upload can hold in memory.
    care_voice_max_upload_bytes: int = 5 * 1024 * 1024
    # One sentence or two per synthesis call. The client splits the reply into sentences and
    # asks for each, so the first one plays while the rest are made.
    care_voice_max_tts_chars: int = 600
    # Local diagnosis only. When set, every clip and Whisper's full answer are kept in this
    # directory so transcription can be judged against what was actually said. Customer audio is
    # personal data: never set this anywhere but a developer's own machine.
    care_voice_debug_dir: str = ""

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
    #
    # TESTED 2026-08-23 on the 8GB dev machine, and it still cannot be the default here.
    #
    # It was switched to True on the reasoning that (a) care moved to DeepInfra so the resident
    # 4.4GB local LLM is gone, and (b) preloading moves WHEN the encoder loads rather than
    # adding memory, since the first care turn loads it lazily anyway.
    #
    # Both points are true and the boot still hung. Two attempts, one with the training job
    # running and one on an otherwise-idle box, both stalled past nine minutes at the torch
    # load with ~130MB free, and the port never bound. The original warning above is accurate:
    # on this hardware a slow first turn is survivable and a boot that never finishes is not.
    #
    # It was NOT a network stall — the weights are cached locally and the loader is now pinned
    # offline (see knowledge_search.prefer_cached_encoder), which removed that variable and
    # changed nothing. It is RAM.
    #
    # What staying off costs: care routing's stage two (app/ml/intent_search.py) refuses to run
    # unless its index is already warm, because route() is called synchronously inside an async
    # request handler and must never load torch there. So held-out paraphrase recall is 46.4%
    # here instead of the 78.6% the feature is calibrated to deliver. The feature is built and
    # tested; it is waiting on memory, not on code.
    #
    # Set PRELOAD_CARE_ENCODER_ON_STARTUP=true on a host with real headroom (rule of thumb:
    # ~1GB free at boot beyond the usual working set) and confirm the port binds before
    # relying on it.
    preload_care_encoder_on_startup: bool = False

    # Allow the knowledge-base encoder to be loaded at all.
    #
    # Separate from the preload flag above, which only decides *when* it loads. This decides
    # whether it may load at any point, and it exists because the lazy path has a failure mode
    # the retry logic in knowledge_search cannot see: on a host with no memory headroom the
    # load does not raise, it *stalls*. SentenceTransformer never returns, the event loop it
    # was called from never runs again, and the whole API stops answering — fraud scoring and
    # transfers included, because they share the process. Observed twice on an 8GB machine
    # with swap exhausted: the port stayed bound, health checks timed out past 60s, and the
    # process would not respond to SIGTERM.
    #
    # Everything downstream already treats a missing encoder as normal: get_embedder() returns
    # None, retrieval returns no chunks, and care answers without knowledge-base grounding.
    # That is a real loss — the assistant stops quoting the bank's published policy — but it is
    # a smaller loss than the platform being down, and it is reversible with a restart.
    #
    # Set CARE_KB_ENCODER_ENABLED=false on a host that cannot afford torch alongside the rest
    # of the stack. Leave it true anywhere with headroom.
    care_kb_encoder_enabled: bool = True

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

    @field_validator("secret_key", mode="after")
    @classmethod
    def _no_placeholder_signing_key(cls, v, info):
        """Never sign platform JWTs with the key printed in this file.

        The placeholder used to be accepted everywhere except a production deployment that also
        opted in to ENFORCE_PRODUCTION_HARDENING. Forgetting either variable left every JWT
        forgeable by anyone who has read the repository. Now:

        * ENVIRONMENT=production with no real key: kept as-is so startup refuses (see
          production_hardening.assert_production_hardening), loudly, instead of running.
        * anything else: replaced with a random per-process key. Sessions do not survive a
          restart, which is the nudge to set SECRET_KEY, but nothing is ever signed with a
          publicly known value.
        """
        value = (v or "").strip()
        if value and value != _PLACEHOLDER_SECRET_KEY:
            return value
        env = str((info.data or {}).get("environment") or "").strip().lower()
        if env == "production":
            return value
        import logging
        import secrets as _secrets

        logging.getLogger(__name__).warning(
            "SECRET_KEY is unset or the repository placeholder; using a random per-process key. "
            "Set SECRET_KEY so platform sessions survive restarts."
        )
        return _secrets.token_urlsafe(48)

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
