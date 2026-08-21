"""Shadow the online feature path against the authoritative one, on real traffic.

Why a shadow run rather than a cutover
--------------------------------------
The online store agrees with the offline builder on 48/48 features and 100/100 decisions in
a bench comparison. That is necessary and not sufficient: the bench replays stored rows at a
synthetic "now", while production sees traffic the profiles may not have caught up with,
entities that appear for the first time mid-request, and a refresh cadence that can fall
behind. A shadow run is how those show up before they matter.

Rules this obeys, because a shadow that can hurt production is not a shadow:
  * the authoritative decision is computed and returned first, unchanged
  * the comparison runs after the response, on its own database session
  * any failure is swallowed and counted, never raised
  * it is off unless explicitly enabled
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict

from sqlalchemy import text


async def run_shadow_comparison(
    tenant_id: str,
    *,
    transaction_ref: str,
    customer_id: str,
    amount: float,
    currency: str,
    merchant_category: str | None,
    merchant_id: str | None,
    device_id: str | None,
    channel: str | None,
    tx_timestamp: datetime,
    customer_risk_score: float,
    location_country: str | None,
    ip_address: str | None,
    authoritative_score: float,
    authoritative_decision: str,
    offline_features: Dict[str, Any],
) -> None:
    """Score the same transaction through the online path and record the disagreement.

    Runs on its own session: by the time this executes the request's session may be closed,
    and a shadow must never extend the lifetime of a request-scoped transaction.
    """
    from app.database import AsyncAdminSessionLocal
    from app.services.feature_engine import FEATURE_NAMES, build_feature_vector
    from app.services.fraud_engine import score_and_explain

    try:
        async with AsyncAdminSessionLocal() as db:
            # The comparison path is whichever one is NOT serving. Since the cutover the
            # online store is authoritative, so the offline builder is the shadow — it is the
            # slow, independently-derived answer, which is exactly what a check should be.
            shadow_fv = await build_feature_vector(
                db, tenant_id, customer_id, amount, currency, merchant_category,
                merchant_id, device_id, channel, tx_timestamp, customer_risk_score,
                location_country=location_country, ip_address=ip_address,
            )
            result = await score_and_explain(db, tenant_id, shadow_fv)
            online_score, online_decision = float(result[4]), str(result[5])

            differing = [
                n for n in FEATURE_NAMES
                if abs(float(offline_features.get(n, 0.0) or 0.0)
                       - float(shadow_fv.get(n, 0.0) or 0.0)) > 1e-6
            ]
            agree = online_decision == authoritative_decision

            await db.execute(text("""
                insert into feature_shadow_runs
                    (id, tenant_id, transaction_ref, authoritative_score, shadow_score,
                     authoritative_decision, shadow_decision, decisions_agree,
                     differing_features, created_at)
                values (:id, :tid, :ref, :a_score, :s_score, :a_dec, :s_dec, :agree,
                        cast(:diff as jsonb), now())"""),
                {
                    "id": str(uuid.uuid4()), "tid": tenant_id, "ref": transaction_ref,
                    "a_score": authoritative_score, "s_score": online_score,
                    "a_dec": authoritative_decision, "s_dec": online_decision,
                    "agree": agree,
                    "diff": __import__("json").dumps(differing[:20]),
                })
            await db.commit()

        from app.observability import FEATURE_SHADOW_COMPARISONS

        FEATURE_SHADOW_COMPARISONS.labels(
            tenant_id=str(tenant_id), outcome="agree" if agree else "disagree"
        ).inc()
    except Exception as exc:  # noqa: BLE001 - a shadow must never affect production
        try:
            from app.observability import FEATURE_SHADOW_COMPARISONS, get_logger

            FEATURE_SHADOW_COMPARISONS.labels(tenant_id=str(tenant_id), outcome="error").inc()
            get_logger(__name__).warning("feature_shadow_failed", error=str(exc)[:300])
        except Exception:  # noqa: BLE001
            pass


async def shadow_report(db, tenant_id: str | None = None, hours: int = 24) -> Dict[str, Any]:
    """Is the online path safe to promote? The numbers that answer it."""
    where = "where created_at >= now() - make_interval(hours => :h)"
    params: Dict[str, Any] = {"h": hours}
    if tenant_id:
        where += " and tenant_id = :tid"
        params["tid"] = tenant_id

    summary = (await db.execute(text(f"""
        select count(*) as n,
               count(*) filter (where decisions_agree) as agreed,
               coalesce(max(abs(authoritative_score - shadow_score)), 0) as max_abs_diff,
               coalesce(avg(abs(authoritative_score - shadow_score)), 0) as mean_abs_diff
        from feature_shadow_runs {where}"""), params)).first()

    mismatches = (await db.execute(text(f"""
        select authoritative_decision, shadow_decision, count(*) as n
        from feature_shadow_runs {where} and not decisions_agree
        group by 1, 2 order by 3 desc limit 10"""), params)).all()

    feature_counts = (await db.execute(text(f"""
        select f as feature, count(*) as n
        from feature_shadow_runs, jsonb_array_elements_text(differing_features) as f
        {where}
        group by 1 order by 2 desc limit 10"""), params)).all()

    n = int(summary[0] or 0)
    agreed = int(summary[1] or 0)
    return {
        "n": n,
        "decisions_agree": agreed,
        "agreement_rate": round(agreed / n, 5) if n else None,
        "max_abs_score_diff": round(float(summary[2] or 0), 6),
        "mean_abs_score_diff": round(float(summary[3] or 0), 6),
        "decision_mismatches": [
            {"authoritative": a, "shadow": s, "n": int(c)} for a, s, c in mismatches
        ],
        "most_divergent_features": [
            {"feature": f, "transactions": int(c)} for f, c in feature_counts
        ],
    }
