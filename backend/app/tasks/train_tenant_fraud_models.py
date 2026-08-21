"""Train and register a fraud model per tenant.

Why per tenant
--------------
Routing already prefers a tenant's own active model and falls back to the packaged one
(``resolve_model_route``), but training was global: ``_load_real_samples`` had no tenant
filter, so the "shared" model was fitted across every tenant's transactions at once. Two
problems with that, one commercial and one statistical.

Commercially, "your model is trained on other banks' transactions" is a question a pilot
will ask, and there is no good answer to it.

Statistically, tenants have different books and, here, different data-generating processes.
Mixing them makes the model learn an average that belongs to nobody: filling one tenant's
missing IP column collapsed the strongest network feature for *all* tenants, from rank 4 to
rank 29, because the model could not tell the two populations apart.

Minimum data
------------
A tenant with too few labelled transactions gets a worse model from its own data than from
the shared one, so it keeps the fallback rather than being given a bad private model. That
is the honest trade: per-tenant where the data supports it, shared where it does not, and
the tenant's route says which it got.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

MIN_LABELLED_ROWS = 1000
MIN_FRAUD_ROWS = 50


def _tenant_model_dir(tenant_id: str) -> Path:
    from app.model_paths import repo_root

    return Path(__file__).resolve().parents[2] / "models" / "tenants" / str(tenant_id) / "fraud"


async def _tenant_label_counts(db, tenant_id: str) -> tuple[int, int]:
    from sqlalchemy import text

    row = (await db.execute(
        text("""
            select count(*) as n,
                   count(*) filter (where f.classification = 'CONFIRMED_FRAUD') as n_fraud
            from transactions t
            join fraud_outcomes f on f.transaction_id = t.id
            where t.tenant_id = :tid
              and f.classification in ('CONFIRMED_FRAUD', 'CONFIRMED_LEGIT', 'FALSE_POSITIVE')
        """),
        {"tid": tenant_id},
    )).first()
    return int(row[0] or 0), int(row[1] or 0)


def _train_one(tenant_id: str, out_dir: Path, limit: int) -> Dict[str, Any]:
    """Run training in a subprocess.

    A subprocess rather than an in-process call because training mutates process-global
    state — env vars, the model output path, loaded artifacts — and a failure part way
    through one tenant must not leave the next tenant's run reading someone else's config.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "FRAUD_TRAIN_MODE": "real",
        "FRAUD_TRAIN_TENANT_ID": str(tenant_id),
        "FRAUD_TRAIN_LIMIT": str(limit),
        "FRAUD_MODEL_OUT_DIR": str(out_dir),
        "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
    }
    proc = subprocess.run(
        [sys.executable, "-m", "app.ml.train"],
        env=env, capture_output=True, text=True,
        cwd=str(Path(__file__).resolve().parents[2]),
    )
    ok = proc.returncode == 0
    auc = None
    card = out_dir / "model_card.json"
    if ok and card.exists():
        try:
            auc = json.loads(card.read_text())["performance_metrics"]["auc_roc"]
        except Exception:  # noqa: BLE001
            auc = None
    return {"ok": ok, "auc": auc, "stderr": proc.stderr[-800:] if not ok else ""}


async def _register(db, tenant_id: str, out_dir: Path, auc: float | None) -> str:
    """Point the tenant's active route at its own model."""
    from sqlalchemy import text

    version = f"tenant-{datetime.now(timezone.utc):%Y%m%d%H%M%S}"
    uri = f"file://{out_dir}"
    # Retire whatever was active; a tenant has exactly one active fraud model.
    await db.execute(
        text("""update model_registry set status = 'retired'
                where tenant_id = :tid and model_type = 'fraud' and status = 'active'"""),
        {"tid": tenant_id},
    )
    await db.execute(
        text("""
            insert into model_registry
                (id, model_type, tenant_id, version, artifact_uri, feature_contract_version,
                 mapper_version, status, metadata_json, activated_at, created_at)
            values (:id, 'fraud', :tid, :version, :uri, 'v1', 'v1', 'active',
                    cast(:meta as json), now(), now())
        """),
        {
            "id": str(uuid.uuid4()), "tid": tenant_id, "version": version, "uri": uri,
            "meta": json.dumps({
                "trained_per_tenant": True,
                "auc_roc": auc,
                "note": "trained only on this tenant's transactions",
            }),
        },
    )
    return version


async def train_tenant_fraud_models(limit: int = 20000, dry_run: bool = False) -> Dict[str, Any]:
    """Train a fraud model for every tenant that has enough labelled data of its own."""
    from sqlalchemy import text

    from app.database import AsyncAdminSessionLocal

    results: list[dict] = []
    async with AsyncAdminSessionLocal() as db:
        tenants = (await db.execute(
            text("select id, name from tenant_banks order by name")
        )).all()

        for tid, name in tenants:
            tid = str(tid)
            n, n_fraud = await _tenant_label_counts(db, tid)
            entry: Dict[str, Any] = {"tenant": name, "tenant_id": tid,
                                     "labelled": n, "fraud": n_fraud}
            if n < MIN_LABELLED_ROWS or n_fraud < MIN_FRAUD_ROWS:
                entry.update({
                    "action": "fallback",
                    "reason": f"needs >={MIN_LABELLED_ROWS} labelled and >={MIN_FRAUD_ROWS} fraud",
                })
                results.append(entry)
                continue
            if dry_run:
                entry["action"] = "would_train"
                results.append(entry)
                continue

            out_dir = _tenant_model_dir(tid)
            r = _train_one(tid, out_dir, limit)
            if not r["ok"]:
                entry.update({"action": "failed", "error": r["stderr"][-300:]})
                results.append(entry)
                continue
            version = await _register(db, tid, out_dir, r["auc"])
            await db.commit()
            entry.update({"action": "trained", "auc": r["auc"], "version": version,
                          "artifact": str(out_dir)})
            results.append(entry)

    return {"tenants": results,
            "trained": sum(1 for r in results if r.get("action") == "trained"),
            "fallback": sum(1 for r in results if r.get("action") == "fallback"),
            "failed": sum(1 for r in results if r.get("action") == "failed")}


async def retrain_all_fraud_models(limit: int = 20000) -> Dict[str, Any]:
    """The nightly job: a model per tenant, plus the shared fallback.

    Both halves are needed. Per-tenant models serve the tenants with enough of their own
    labelled data; the shared model is what a new or small tenant is routed to until it has
    any, so letting it go stale would quietly degrade exactly the tenants least able to
    notice. Per-tenant runs first — if the shared retrain fails, established tenants already
    have fresh models and only the fallback is stale.
    """
    per_tenant = await train_tenant_fraud_models(limit=limit)

    shared: Dict[str, Any]
    try:
        from app.tasks.fraud_train_scheduled import run_fraud_training

        # Scoped to no tenant, so it pools every tenant's data — appropriate here and only
        # here, because this model exists precisely for tenants that have no data of their own.
        os.environ.pop("FRAUD_TRAIN_TENANT_ID", None)
        os.environ.pop("FRAUD_MODEL_OUT_DIR", None)
        shared = {"ok": True, "result": run_fraud_training(limit=limit, mode="real")}
    except Exception as exc:  # noqa: BLE001 - a stale fallback must not fail the whole job
        shared = {"ok": False, "error": str(exc)[:300]}
        try:
            from app.observability import get_logger

            get_logger(__name__).error("shared_fallback_retrain_failed", error=str(exc)[:300])
        except Exception:  # noqa: BLE001
            pass

    return {"per_tenant": per_tenant, "shared_fallback": shared}
