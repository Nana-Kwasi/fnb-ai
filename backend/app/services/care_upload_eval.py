"""
Evaluate trained care intent model against rows from an uploaded care dataset.
"""
from __future__ import annotations

import uuid
from typing import Any

import numpy as np
from sklearn.metrics import precision_recall_fscore_support
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.model_paths import resolve_default_care_intent_joblib_path
from app.models.training_data import TrainingUpload, TrainingUploadRow


def _known_care_intents() -> set[str]:
    """Every intent the engine currently serves, read from the rules rather than listed here.

    This used to be twelve names written into the source. The rule set has since grown to
    thirty-one, and any label outside the original twelve was normalised to "" and its row
    silently dropped — so uploading training data for ACCOUNT_CLOSURE or SORT_CODE produced
    "no valid rows" with nothing to indicate that the label itself was the problem.

    Reading the rules means a new intent added to the spreadsheet is trainable immediately,
    without a code change that nobody would think to make.
    """
    try:
        from pathlib import Path

        from app.ml.care_rules_loader import load_intent_rules

        intents, _ = load_intent_rules(Path(__file__).resolve().parents[1] / "ml" / "data")
        found = {(r.get("id") or "").strip().upper() for r in intents if (r.get("id") or "").strip()}
        if found:
            # A routable intent and a trainable label are not the same set, and OUT_OF_SCOPE is
            # the case that separates them. It must never be a routing destination — it owns no
            # phrases, and when it briefly did (a copy-pasted row in the sheet) it competed with
            # a real product intent for the same words. But it is exactly the label a bank needs
            # in order to teach the classifier what NOT to answer, so a training upload tagged
            # OUT_OF_SCOPE has to be accepted. Deriving this set from the routing rules alone
            # dropped those rows silently.
            return found | {"OUT_OF_SCOPE"}
    except Exception:  # noqa: BLE001 - fall back rather than block training
        pass
    # Only reached if the rules cannot be read at all.
    return {
        "BALANCE_INQUIRY", "FRAUD_DISPUTE", "ACCOUNT_LOCKED", "HUMAN_ESCALATION",
        "TRANSACTION_HISTORY", "CARD_BLOCK", "PIN_RESET", "BRANCH_ATM",
        "COMPLAINT", "CONTACT_SUPPORT", "GENERAL_SUPPORT", "SECURITY_GUIDANCE",
    }


def _normalize_care_intent_label(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    u = s.upper().replace("-", "_").replace(" ", "_")
    if u in _known_care_intents():
        return u
    # Older or third-party vocabularies mapped onto the current names.
    key = s.lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "fraud_report": "FRAUD_DISPUTE",
        "fraud_inquiry": "FRAUD_DISPUTE",
        "dispute_transaction": "FRAUD_DISPUTE",
        "account_access": "ACCOUNT_LOCKED",
        "account_locked": "ACCOUNT_LOCKED",
        "card_issue": "CARD_BLOCK",
        "pin_reset": "PIN_RESET",
        "card_block": "CARD_BLOCK",
        "freeze_card": "CARD_BLOCK",
        "transaction_history": "TRANSACTION_HISTORY",
        "transfer_problem": "TRANSACTION_HISTORY",
        "billing_charge": "COMPLAINT",
        "payment_methods": "GENERAL_SUPPORT",
        "loan_inquiry": "LOAN_APPLICATION",
        "loan_query": "LOAN_APPLICATION",
        "refund_request": "COMPLAINT",
        "contact_support": "CONTACT_SUPPORT",
        "other": "OUT_OF_SCOPE",
    }
    mapped = aliases.get(key, "")
    # An alias is only honoured if it names an intent that still exists.
    return mapped if mapped in _known_care_intents() else ""


def _extract_text_intent(payload: dict) -> tuple[str, str]:
    lower = {str(k).strip().lower(): v for k, v in (payload or {}).items()}
    text = (
        # message_text first: it is the canonical field name the upload contract requires,
        # and it was missing from this list. A file therefore could not satisfy both halves
        # of the system at once — uploading demanded message_text, training demanded one of
        # the aliases below, and neither would accept what the other produced.
        lower.get("message_text")
        or lower.get("text")
        or lower.get("prompt")
        or lower.get("message")
        or lower.get("utterance")
        or lower.get("query")
        or lower.get("question")
        or ""
    )
    intent_raw = (
        lower.get("intent")
        or lower.get("label")
        or lower.get("intent_name")
        or lower.get("category")
        or ""
    )
    return str(text).strip(), _normalize_care_intent_label(str(intent_raw).strip())


def _extract_raw_intent(payload: dict) -> str:
    lower = {str(k).strip().lower(): v for k, v in (payload or {}).items()}
    raw = (
        lower.get("intent")
        or lower.get("label")
        or lower.get("intent_name")
        or lower.get("category")
        or ""
    )
    return str(raw).strip()


def _classification_breakdown(y_true: list[str], y_pred: list[str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    labels = sorted(set(y_true) | set(y_pred))
    y_true_arr = np.asarray(y_true, dtype=object)
    y_pred_arr = np.asarray(y_pred, dtype=object)
    p, r, f1, support = precision_recall_fscore_support(
        y_true_arr,
        y_pred_arr,
        labels=labels,
        average=None,
        zero_division=0,
    )
    per_intent = []
    for i, label in enumerate(labels):
        per_intent.append(
            {
                "intent": str(label),
                "precision": float(p[i]),
                "recall": float(r[i]),
                "f1": float(f1[i]),
                "support": int(support[i]),
            }
        )

    idx = {lab: i for i, lab in enumerate(labels)}
    matrix = [[0 for _ in labels] for _ in labels]
    for t, p_lab in zip(y_true, y_pred):
        matrix[idx[str(t)]][idx[str(p_lab)]] += 1
    confusion = {"labels": labels, "matrix": matrix}
    return per_intent, confusion


async def _resolve_care_model_path(db: AsyncSession, tenant_id: uuid.UUID | None) -> tuple[Path, str]:
    """Locate the care model that actually serves this tenant, and say which one it is.

    This used to call resolve_default_care_intent_joblib_path() unconditionally, so the
    "test on upload" panel scored a bank's own messages against the shared model built from
    the rule phrases — never against the model trained on that bank's data. The number it
    showed was real, but it was measuring something nobody deploys.
    """
    from app.models.model_registry import ModelRegistry
    from app.services.artifact_store import fetch_artifact_uri_to_local_path

    if tenant_id is not None:
        row = (await db.execute(
            select(ModelRegistry)
            .where(
                ModelRegistry.tenant_id == tenant_id,
                ModelRegistry.model_type == "care",
                ModelRegistry.status == "active",
            )
            .order_by(ModelRegistry.created_at.desc())
        )).scalars().first()
        if row is not None:
            local = fetch_artifact_uri_to_local_path(row.artifact_uri)
            if local is not None:
                path = local / "care_intent_model.joblib" if local.is_dir() else local
                if path.exists():
                    return path, f"tenant model {row.version}"

    path = resolve_default_care_intent_joblib_path()
    return path, "shared model (no tenant model registered)"


def _load_care_model_at(model_path: Path):
    import joblib

    if not model_path.exists():
        raise RuntimeError("Care model not found. Train care model first.")
    model = joblib.load(model_path)
    pipeline = model.get("pipeline")
    le = model.get("label_encoder")
    if pipeline is None:
        raise RuntimeError("Care model is invalid (missing pipeline).")
    if le is None:
        raise RuntimeError("Care model is invalid (missing label_encoder).")
    return pipeline, le


async def build_care_upload_examples(db: AsyncSession, upload_id: uuid.UUID) -> list[tuple[str, str]]:
    """Return (text, intent) pairs from a care upload's stored rows — for a self-contained
    holdout validation that trains a fresh classifier on this dataset's own intents."""
    up = (await db.execute(select(TrainingUpload).where(TrainingUpload.id == upload_id))).scalar_one_or_none()
    if not up or up.model_type != "care":
        raise ValueError("Upload not found or not a care upload.")
    rows = (await db.execute(
        select(TrainingUploadRow).where(TrainingUploadRow.upload_id == upload_id)
        .order_by(TrainingUploadRow.row_index.asc())
    )).scalars().all()
    out: list[tuple[str, str]] = []
    for r in rows:
        p = r.payload or {}
        text = str(p.get("text") or p.get("message_text") or p.get("message") or "").strip()
        intent = str(p.get("intent") or p.get("label") or "").strip()
        if text and intent:
            out.append((text, intent))
    return out


async def evaluate_care_upload(
    db: AsyncSession,
    upload_id: uuid.UUID,
    sample_max: int = 300,
) -> dict[str, Any]:
    upload = (await db.execute(select(TrainingUpload).where(TrainingUpload.id == upload_id))).scalar_one_or_none()
    if not upload or upload.model_type != "care":
        raise ValueError("Upload not found or not a care upload.")
    if upload.status != "TRAINED":
        raise ValueError("Upload must be in TRAINED status (run manual train first).")

    rows_q = await db.execute(
        select(TrainingUploadRow).where(TrainingUploadRow.upload_id == upload_id).order_by(TrainingUploadRow.row_index.asc())
    )
    row_orms = rows_q.scalars().all()
    if not row_orms:
        raise ValueError("No rows in upload.")

    meta_tenant = (upload.meta or {}).get("tenant_id") if isinstance(upload.meta, dict) else None
    tenant_uuid = uuid.UUID(str(meta_tenant)) if meta_tenant else None
    model_path, model_label = await _resolve_care_model_path(db, tenant_uuid)
    pipeline, le = _load_care_model_at(model_path)
    valid_rows: list[tuple[int, str, str]] = []
    skipped = 0
    for r in row_orms:
        p = r.payload or {}
        text, intent = _extract_text_intent(p)
        if not text or not intent:
            skipped += 1
            continue
        valid_rows.append((int(r.row_index), text, intent))

    # Prefer exact row-index holdout captured at retrain time.
    holdout_indices = (upload.meta or {}).get("care_holdout_row_indices") or []
    if isinstance(holdout_indices, list) and holdout_indices:
        idx_set = {int(x) for x in holdout_indices}
        eval_rows = [row for row in valid_rows if row[0] in idx_set]
    else:
        # Fallback for older metadata: deterministic random holdout.
        holdout_size = int((upload.meta or {}).get("care_holdout_test_rows") or 0)
        if holdout_size > 0 and len(valid_rows) >= holdout_size:
            idx = list(range(len(valid_rows)))
            import random

            rng = random.Random(upload_id.int & 0xFFFFFFFF)
            rng.shuffle(idx)
            holdout_ids = set(idx[:holdout_size])
            eval_rows = [row for i, row in enumerate(valid_rows) if i in holdout_ids]
        else:
            eval_rows = valid_rows

    holdout_total = len(eval_rows)
    if holdout_total > sample_max:
        # Take a deterministic spread rather than the first N by row index. A prefix follows
        # whatever order the file was written in, so a dataset grouped by intent would have
        # been scored on only the intents that happened to sort first.
        import random as _random

        picks = sorted(_random.Random(upload_id.int & 0xFFFFFFFF).sample(range(holdout_total), sample_max))
        eval_rows = [eval_rows[i] for i in picks]

    texts = [t for _, t, _ in eval_rows]
    y_true = [intent for _, _, intent in eval_rows]

    if len(texts) < 10:
        raise ValueError("Too few valid rows for care test (need at least 10 rows with text+intent).")

    preds_idx = pipeline.predict(texts)
    y_pred: list[str] = []
    for idx in preds_idx:
        try:
            y_pred.append(str(le.inverse_transform([int(idx)])[0]))
        except Exception:
            y_pred.append(str(idx))

    correct = sum(1 for a, b in zip(y_true, y_pred) if a == b)
    acc = float(correct / max(1, len(y_true)))
    per_intent, confusion = _classification_breakdown(y_true, y_pred)
    samples: list[dict[str, Any]] = []
    for i in range(min(15, len(texts))):
        samples.append(
            {
                "text": texts[i][:120],
                "label": y_true[i],
                "predicted_intent": y_pred[i],
                "correct": y_true[i] == y_pred[i],
            }
        )

    meta = dict(upload.meta or {})
    meta["last_eval"] = {
        "n_scored": len(texts),
        "n_skipped": skipped,
        "accuracy": acc,
        "auc": None,
    }
    upload.meta = meta
    await db.flush()

    return {
        "upload_id": str(upload_id),
        "n_scored": len(texts),
        "n_skipped": skipped,
        "accuracy": acc,
        "auc": None,
        "retrain_locked": False,
        "samples": samples,
        "per_intent": per_intent,
        "confusion": confusion,
        # Name the model and the sample, so the panel states what it measured rather than
        # leaving the reader to assume it was the tenant's deployed model on the full holdout.
        "scored_model": model_label,
        "holdout_total": holdout_total,
        "sampled": holdout_total > len(texts),
    }


async def evaluate_care_external_rows(
    rows: list[dict],
    sample_max: int = 1000,
    db: AsyncSession | None = None,
    tenant_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    if not rows:
        raise ValueError("No rows found in test file.")

    # Score against the tenant's own model when we know which tenant is being tested;
    # otherwise fall back to the shared one, as this endpoint always used to.
    if db is not None and tenant_id is not None:
        model_path, model_label = await _resolve_care_model_path(db, tenant_id)
    else:
        model_path, model_label = resolve_default_care_intent_joblib_path(), "shared model"
    pipeline, le = _load_care_model_at(model_path)
    valid_rows: list[tuple[str, str]] = []
    skipped = 0
    for p in rows[: max(1, sample_max)]:
        text, intent = _extract_text_intent(p or {})
        if not text or not intent:
            skipped += 1
            continue
        valid_rows.append((text, intent))

    if len(valid_rows) < 10:
        raise ValueError("Too few valid rows for care test (need at least 10 rows with text+intent).")

    texts = [t for t, _ in valid_rows]
    y_true = [intent for _, intent in valid_rows]
    preds_idx = pipeline.predict(texts)
    y_pred: list[str] = []
    for idx in preds_idx:
        try:
            y_pred.append(str(le.inverse_transform([int(idx)])[0]))
        except Exception:
            y_pred.append(str(idx))

    correct = sum(1 for a, b in zip(y_true, y_pred) if a == b)
    acc = float(correct / max(1, len(y_true)))
    per_intent, confusion = _classification_breakdown(y_true, y_pred)
    samples: list[dict[str, Any]] = []
    for i in range(min(15, len(texts))):
        samples.append(
            {
                "text": texts[i][:120],
                "label": y_true[i],
                "predicted_intent": y_pred[i],
                "correct": y_true[i] == y_pred[i],
            }
        )

    return {
        "upload_id": "external_holdout",
        "n_scored": len(texts),
        "n_skipped": skipped,
        "accuracy": acc,
        "auc": None,
        "retrain_locked": False,
        "samples": samples,
        "per_intent": per_intent,
        "confusion": confusion,
        "scored_model": model_label,
        "holdout_total": len(texts),
        "sampled": False,
    }


async def summarize_care_label_mapping(
    db: AsyncSession,
    upload_id: uuid.UUID,
) -> dict[str, Any]:
    upload = (await db.execute(select(TrainingUpload).where(TrainingUpload.id == upload_id))).scalar_one_or_none()
    if not upload or upload.model_type != "care":
        raise ValueError("Upload not found or not a care upload.")

    rows_q = await db.execute(
        select(TrainingUploadRow).where(TrainingUploadRow.upload_id == upload_id).order_by(TrainingUploadRow.row_index.asc())
    )
    rows = rows_q.scalars().all()
    if not rows:
        raise ValueError("No rows in upload.")

    grouped: dict[tuple[str, str], int] = {}
    for r in rows:
        payload = r.payload or {}
        raw = _extract_raw_intent(payload)
        mapped = _normalize_care_intent_label(raw) if raw else ""
        k = (raw or "(empty)", mapped or "(ignored)")
        grouped[k] = grouped.get(k, 0) + 1

    pairs = sorted(grouped.items(), key=lambda kv: kv[1], reverse=True)
    rows_out = [
        {
            "raw_label": raw,
            "mapped_intent": mapped,
            "count": count,
        }
        for (raw, mapped), count in pairs
    ]
    ignored = sum(item["count"] for item in rows_out if item["mapped_intent"] == "(ignored)")
    return {
        "upload_id": str(upload_id),
        "total_rows": len(rows),
        "ignored_rows": ignored,
        "rows": rows_out,
    }

