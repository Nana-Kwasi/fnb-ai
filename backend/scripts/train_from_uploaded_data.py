"""
Train fraud/care models from uploaded training rows stored in DB.

Usage:
  cd backend && python scripts/train_from_uploaded_data.py --model fraud --upload-id <uuid>
  cd backend && python scripts/train_from_uploaded_data.py --model care --upload-id <uuid>
"""

import argparse
import asyncio
import csv
import json
import os
import random
import re
import subprocess
import sys
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
os.chdir(BACKEND)

from app.database import AsyncSessionLocal
from app.models.training_data import TrainingUpload, TrainingUploadRow
from app.tasks.care_train_scheduled import train_intent_from_external_jsonl

# Read the column names and the label vocabulary from the same module the upload validator and
# the console preview use. This script runs as a subprocess, so it used to carry its own copies;
# they drifted, and a file that passed validation was then rejected by the trainer for having no
# usable rows. One implementation means the preview and the training run can only agree.
from app.services.care_upload_eval import (
    _extract_raw_intent,
    _extract_text_intent,
    _known_care_intents,
)


async def _mark_training_started(upload_id: uuid.UUID) -> TrainingUpload:
    async with AsyncSessionLocal() as db:
        upload = (await db.execute(select(TrainingUpload).where(TrainingUpload.id == upload_id))).scalar_one_or_none()
        if not upload:
            raise RuntimeError(f"Upload not found: {upload_id}")
        upload.status = "TRAINING"
        m = dict(upload.meta or {})
        m.pop("retrain_locked", None)
        m.pop("last_eval", None)
        m.pop("last_error", None)
        m["training_started_at"] = datetime.now(timezone.utc).isoformat()
        upload.meta = m or None
        await db.commit()
        return upload


async def _fetch_rows(upload_id: uuid.UUID) -> list[dict]:
    async with AsyncSessionLocal() as db:
        rows_q = await db.execute(
            select(TrainingUploadRow).where(TrainingUploadRow.upload_id == upload_id).order_by(TrainingUploadRow.row_index.asc())
        )
        rows = []
        for r in rows_q.scalars().all():
            payload = dict(r.payload or {})
            payload["__row_index"] = int(r.row_index)
            rows.append(payload)
        return rows


async def _load_rows(upload_id: uuid.UUID) -> tuple[TrainingUpload, list[dict]]:
    upload = await _mark_training_started(upload_id)
    rows = await _fetch_rows(upload_id)
    return upload, rows


async def _mark_status(
    upload_id: uuid.UUID,
    status: str,
    error: str | None = None,
    extra_meta: dict | None = None,
) -> None:
    async with AsyncSessionLocal() as db:
        upload = (await db.execute(select(TrainingUpload).where(TrainingUpload.id == upload_id))).scalar_one_or_none()
        if upload:
            upload.status = status
            m = dict(upload.meta or {})
            now_iso = datetime.now(timezone.utc).isoformat()
            if status == "FAILED" and error:
                m["last_error"] = error[:500]
            elif status in {"TRAINED", "TRAINING"}:
                m.pop("last_error", None)
            if extra_meta:
                m.update(extra_meta)
            if status == "TRAINED":
                m["last_retrained_at"] = now_iso
                started_s = m.get("training_started_at")
                if started_s:
                    try:
                        started = datetime.fromisoformat(str(started_s).replace("Z", "+00:00"))
                        ended = datetime.fromisoformat(now_iso.replace("Z", "+00:00"))
                        m["last_training_duration_s"] = round(max(0.0, (ended - started).total_seconds()), 3)
                    except Exception:
                        pass
                m.pop("training_started_at", None)
            elif status == "FAILED":
                started_s = m.get("training_started_at")
                if started_s:
                    try:
                        started = datetime.fromisoformat(str(started_s).replace("Z", "+00:00"))
                        ended = datetime.fromisoformat(now_iso.replace("Z", "+00:00"))
                        m["last_training_duration_s"] = round(max(0.0, (ended - started).total_seconds()), 3)
                    except Exception:
                        pass
                m.pop("training_started_at", None)
            upload.meta = m or None
            await db.commit()


def _run(cmd: list[str], env: dict | None = None) -> None:
    result = subprocess.run(cmd, env=env, cwd=str(BACKEND), capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise RuntimeError(f"Command failed ({result.returncode}): {' '.join(cmd)}\n{result.stderr or result.stdout}")


def _sha256_path(path: Path) -> str | None:
    if not path.exists():
        return None
    import hashlib

    h = hashlib.sha256()
    if path.is_file():
        with open(path, "rb") as f:
            while True:
                chunk = f.read(1024 * 1024)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()
    files = sorted([p for p in path.rglob("*") if p.is_file()])
    if not files:
        return None
    for fp in files:
        rel = str(fp.relative_to(path)).replace("\\", "/").encode("utf-8")
        h.update(rel)
        with open(fp, "rb") as f:
            while True:
                chunk = f.read(1024 * 1024)
                if not chunk:
                    break
                h.update(chunk)
    return h.hexdigest()


def _tenant_model_dir(tenant_id: str, model_type: str, challenger: bool = False) -> Path:
    """Per-tenant artifact directory: models/tenants/<tenant_id>/<model_type>/.

    The shared models/<model_type>/ stays as the global default/fallback model used by
    tenants that have not trained their own; each trained bank gets an isolated copy here.
    When ``challenger`` is set, the model goes to a separate <model_type>_challenger folder so
    it does not overwrite the live champion — it becomes a shadow model to compare against it.
    """
    sub = f"{model_type}_challenger" if challenger else model_type
    return BACKEND / "models" / "tenants" / str(tenant_id) / sub


async def _register_challenger_artifact(tenant_id: str, model_type: str, artifact_uri: str) -> None:
    """Register (or refresh) a SHADOW (challenger) registry entry pointing at the challenger
    artifact, WITHOUT touching the active champion. Inference then scores both in parallel."""
    from app.models.model_registry import ModelRegistry

    async with AsyncSessionLocal() as session:
        existing = (
            await session.execute(
                select(ModelRegistry).where(
                    ModelRegistry.tenant_id == uuid.UUID(str(tenant_id)),
                    ModelRegistry.model_type == model_type,
                    ModelRegistry.status == "shadow",
                ).order_by(ModelRegistry.created_at.desc())
            )
        ).scalars().first()
        if existing:
            existing.artifact_uri = artifact_uri
        else:
            version = f"challenger-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}"
            session.add(ModelRegistry(
                model_type=model_type,
                tenant_id=uuid.UUID(str(tenant_id)),
                version=version,
                artifact_uri=artifact_uri,
                feature_contract_version="v1",
                mapper_version="v1",
                status="shadow",
            ))
        await session.commit()


async def _point_registry_at_tenant_artifact(tenant_id: str, model_type: str, artifact_uri: str) -> None:
    """Repoint the tenant's registered model(s) at the isolated per-tenant artifact so that
    inference actually loads that bank's own model instead of the shared default. Updates the
    active entries (or all of the tenant's entries for this model type if none is active)."""
    from app.models.model_registry import ModelRegistry

    async with AsyncSessionLocal() as session:
        rows = (
            await session.execute(
                select(ModelRegistry).where(
                    ModelRegistry.tenant_id == uuid.UUID(str(tenant_id)),
                    ModelRegistry.model_type == model_type,
                )
            )
        ).scalars().all()
        if not rows:
            return
        targets = [r for r in rows if str(r.status).lower() == "active"] or rows
        for r in targets:
            r.artifact_uri = artifact_uri
        await session.commit()


def _train_fraud(upload_id: uuid.UUID, rows: list[dict], tenant_id: str | None = None,
                 as_challenger: bool = False) -> dict:
    data_dir = BACKEND / "app" / "ml" / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    out_csv = data_dir / f"uploaded_fraud_{upload_id}.csv"
    fieldnames = [
        "tenant_id",
        "customer_id",
        "external_tx_id",
        "amount",
        "currency",
        "tx_timestamp",
        "merchant_category",
        "merchant_id",
        "device_id",
        "ip_address_hash",
        "location_country",
        "channel",
        "classification",
        "source",
        "notes",
    ]
    with open(out_csv, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for r in rows:
            row = {k: r.get(k) for k in fieldnames}
            # Bridge canonical ingest names -> importer names. Uploads are validated
            # against FraudCanonicalV1, which stores transaction_id/account_id, but the
            # fraud importer expects external_tx_id/customer_id. Without this map every
            # row is dropped ("No rows to import") and training fails.
            if not row.get("external_tx_id"):
                row["external_tx_id"] = r.get("transaction_id")
            if not row.get("customer_id"):
                row["customer_id"] = r.get("account_id")
            # The importer requires a per-row tenant_id (UUID); the canonical contract row
            # doesn't carry one, so stamp it from the upload's tenant.
            if not row.get("tenant_id") and tenant_id:
                row["tenant_id"] = tenant_id
            w.writerow(row)

    _run([sys.executable, "scripts/import_fraud_training_csv.py", "--files", out_csv.name])
    env = os.environ.copy()
    env.setdefault("FRAUD_TRAIN_MODE", "real")
    if tenant_id:
        # Train straight into this bank's own directory (no shared-dir transit, no race).
        # Challenger goes to a separate folder so it never overwrites the live champion.
        model_dir = _tenant_model_dir(tenant_id, "fraud", challenger=as_challenger)
        model_dir.mkdir(parents=True, exist_ok=True)
        env["FRAUD_MODEL_OUT_DIR"] = str(model_dir)
        uri = f"file://{model_dir}"
    else:
        model_dir = BACKEND / "models" / "fraud"
        uri = str(model_dir)
    _run([sys.executable, "-m", "app.ml.train"], env=env)
    return {
        "trained_artifact_uri": uri,
        "trained_artifact_sha256": _sha256_path(model_dir),
    }


def _split_train_holdout(
    examples: list[tuple[str, str, int]],
    upload_id: uuid.UUID,
    holdout_ratio: float = 0.2,
) -> tuple[list[tuple[str, str, int]], list[tuple[str, str, int]]]:
    if not examples:
        return [], []
    n = len(examples)
    if n < 20:
        return examples, []

    def _norm_text_key(text: str) -> str:
        t = unicodedata.normalize("NFKC", (text or "").lower())
        t = re.sub(r"[^a-z0-9\s]", " ", t)
        t = " ".join(t.split())
        return t[:160]

    groups: dict[str, list[tuple[str, str, int]]] = {}
    for ex in examples:
        key = _norm_text_key(ex[0])
        groups.setdefault(key, []).append(ex)

    keys = list(groups.keys())
    rng = random.Random(upload_id.int & 0xFFFFFFFF)
    rng.shuffle(keys)

    target = max(1, int(n * holdout_ratio))
    holdout: list[tuple[str, str, int]] = []
    holdout_count = 0
    holdout_keys: set[str] = set()
    for k in keys:
        if holdout_count >= target:
            break
        chunk = groups[k]
        holdout.extend(chunk)
        holdout_count += len(chunk)
        holdout_keys.add(k)

    train = [ex for ex in examples if _norm_text_key(ex[0]) not in holdout_keys]
    if not train:
        # Fallback: avoid empty train due to an oversized first group.
        holdout = holdout[: max(1, n // 10)]
        holdout_row_set = {row_idx for _, _, row_idx in holdout}
        train = [ex for ex in examples if ex[2] not in holdout_row_set]
    return train, holdout


def _train_care(upload_id: uuid.UUID, rows: list[dict], tenant_id: str | None = None,
                as_challenger: bool = False) -> dict:
    data_dir = BACKEND / "app" / "ml" / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    out_jsonl = data_dir / f"uploaded_care_{upload_id}.jsonl"
    holdout_jsonl = data_dir / f"uploaded_care_holdout_{upload_id}.jsonl"

    valid_examples: list[tuple[str, str, int]] = []
    # Count why rows were dropped. A file whose columns are right but whose labels are all
    # unrecognised used to report a missing text column, which sent people off rewriting a
    # header that was already correct.
    missing_text = 0
    unknown_intent: dict[str, int] = {}
    for r in rows:
        text, intent = _extract_text_intent(r or {})
        row_index = int((r or {}).get("__row_index") or 0)
        if not text:
            missing_text += 1
            continue
        if not intent:
            raw = _extract_raw_intent(r or {}) or "(blank)"
            unknown_intent[raw] = unknown_intent.get(raw, 0) + 1
            continue
        valid_examples.append((text, intent, row_index))

    if not valid_examples:
        if unknown_intent and not missing_text:
            worst = sorted(unknown_intent.items(), key=lambda kv: -kv[1])[:8]
            listed = ", ".join(f"{label} ({count} rows)" for label, count in worst)
            raise RuntimeError(
                f"Care upload has no rows with a recognised intent. Unrecognised labels: {listed}. "
                f"Known intents: {', '.join(sorted(_known_care_intents()))}."
            )
        raise RuntimeError(
            "Care upload has no valid rows. Expected a text column named one of "
            "message_text/text/prompt/message/utterance/query/question and an intent column "
            "named one of intent/label/intent_name/category."
        )

    train_examples, holdout_examples = _split_train_holdout(valid_examples, upload_id, holdout_ratio=0.2)
    with open(out_jsonl, "w", encoding="utf-8") as f:
        for text, intent, _ in train_examples:
            f.write(json.dumps({"text": text, "intent": intent}, ensure_ascii=False) + "\n")

    with open(holdout_jsonl, "w", encoding="utf-8") as f:
        for text, intent, _ in holdout_examples:
            f.write(json.dumps({"text": text, "intent": intent}, ensure_ascii=False) + "\n")

    if tenant_id:
        # Train straight into this bank's own care directory.
        target = _tenant_model_dir(tenant_id, "care", challenger=as_challenger) / "care_intent_model.joblib"
        target.parent.mkdir(parents=True, exist_ok=True)
    else:
        target = BACKEND / "app" / "ml" / "models" / "care_intent_model.joblib"
    trained = train_intent_from_external_jsonl(str(out_jsonl), out_path=str(target))
    if not trained:
        raise RuntimeError(
            "Care retrain skipped: too few valid mapped examples after label mapping. "
            "Use Label map to fix/normalize labels, then retrain."
        )
    holdout_row_indices = [row_idx for _, _, row_idx in holdout_examples]
    sha_target = target
    care_uri = f"file://{target}" if tenant_id else str(target)
    return {
        "care_holdout_total_rows": len(valid_examples),
        "care_holdout_train_rows": len(train_examples),
        "care_holdout_test_rows": len(holdout_examples),
        "care_holdout_row_indices": holdout_row_indices,
        "care_holdout_strategy": "grouped_normalized_text",
        "care_holdout_source": str(holdout_jsonl),
        "trained_artifact_uri": care_uri,
        "trained_artifact_sha256": _sha256_path(sha_target),
    }


async def _load_merge_rows(upload_ids: list[uuid.UUID]) -> tuple[uuid.UUID, list[dict], list[uuid.UUID]]:
    primary = upload_ids[0]
    for uid in upload_ids:
        await _mark_training_started(uid)
    all_rows: list[dict] = []
    for uid in upload_ids:
        part = await _fetch_rows(uid)
        for r in part:
            r = dict(r)
            r["__source_upload_id"] = str(uid)
            all_rows.append(r)
    return primary, all_rows, upload_ids


async def main() -> None:
    parser = argparse.ArgumentParser(description="Train model from uploaded DB rows")
    parser.add_argument("--model", choices=["fraud", "care"], required=True)
    parser.add_argument("--upload-id", default=None)
    parser.add_argument(
        "--merge-upload-ids",
        default=None,
        help="Comma-separated UUIDs; global pooled train (concat rows), status written on all uploads.",
    )
    parser.add_argument(
        "--as-challenger",
        action="store_true",
        help="Train into a separate challenger folder and register it as a shadow model "
             "(does NOT replace the live champion).",
    )
    args = parser.parse_args()
    merge_raw = (args.merge_upload_ids or "").strip()
    if merge_raw:
        ids = [uuid.UUID(x.strip()) for x in merge_raw.split(",") if x.strip()]
        if len(ids) < 2:
            raise SystemExit("merge-upload-ids requires at least two UUIDs")
        primary, rows, all_ids = await _load_merge_rows(ids)
        _tid = None  # global-pooled train spans tenants; no single-tenant isolation
    else:
        if not args.upload_id:
            raise SystemExit("Provide --upload-id or --merge-upload-ids")
        upload_id = uuid.UUID(args.upload_id)
        _upload, rows = await _load_rows(upload_id)
        primary = upload_id
        all_ids = [upload_id]
        _tid = str(_upload.tenant_id) if getattr(_upload, "tenant_id", None) else (_upload.meta or {}).get("tenant_id")

    if not rows:
        await _mark_status(primary, "FAILED")
        raise RuntimeError("Upload has no rows.")
    challenger = bool(getattr(args, "as_challenger", False))
    try:
        if args.model == "fraud":
            extra_meta = _train_fraud(primary, rows, _tid, as_challenger=challenger)
        else:
            extra_meta = _train_care(primary, rows, _tid, as_challenger=challenger)
        # For a champion train, repoint the tenant's ACTIVE model at the new artifact. For a
        # challenger, register/refresh a SHADOW entry instead so the champion is untouched and
        # the two run side by side. Skipped for global-pooled runs.
        if _tid and not merge_raw and extra_meta and extra_meta.get("trained_artifact_uri"):
            if challenger:
                await _register_challenger_artifact(_tid, args.model, extra_meta["trained_artifact_uri"])
            else:
                await _point_registry_at_tenant_artifact(_tid, args.model, extra_meta["trained_artifact_uri"])
        if challenger:
            extra_meta = {**(extra_meta or {}), "trained_as_challenger": True}
        if merge_raw:
            extra_meta = {
                **(extra_meta or {}),
                "global_pooled_upload_ids": [str(x) for x in all_ids],
                "global_pooled_row_count": len(rows),
            }
        for uid in all_ids:
            await _mark_status(uid, "TRAINED", extra_meta=extra_meta if uid == primary else {"global_pooled_primary": str(primary)})
    except Exception as exc:
        for uid in all_ids:
            await _mark_status(uid, "FAILED", str(exc))
        raise


if __name__ == "__main__":
    asyncio.run(main())

