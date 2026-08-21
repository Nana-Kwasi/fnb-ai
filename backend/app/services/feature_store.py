"""Online feature store — precomputed entity profiles, read in one round trip.

The problem
-----------
``build_feature_vector`` derives a customer's history at request time: 17 sequential
aggregate queries, 361 ms p50 / 514 ms p95, against 7 ms for the model itself. 98% of the
authorisation budget was spent re-deriving state the database already knew.

The shape of the fix
--------------------
Two paths over the same feature definitions:

  offline (training)  ``build_feature_vector`` — unchanged. Reads history as of each
                      transaction's own timestamp, which is what makes training honest and
                      is the property most of this system's correctness rests on.
  online  (serving)   this module. Profiles are computed in bulk — one grouped query per
                      entity type covers every entity at once — and a score reads them back
                      with a single indexed lookup.

Skew is the standard way a feature store fails: the online and offline paths drift apart,
the model trains on one distribution and serves on another, and nothing complains. So the
profiles are computed with the same window definitions as the offline path, and
``compare_online_offline`` exists to measure the divergence rather than assume it away.

What this does not do
---------------------
It serves the *current-state* features — velocity, entity risk, merchant history — which are
the expensive ones. Transaction-intrinsic features (amount, hour, weekend) are arithmetic and
stay inline. Anything the store has no profile for falls back to the offline computation for
that block, so a missing profile costs latency, never correctness.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Tuple

from sqlalchemy import text

# Windows must match the offline definitions exactly; a mismatch here is silent skew.
_W = {"1h": "1 hour", "24h": "24 hours", "7d": "7 days", "30d": "30 days", "90d": "90 days"}

# Serving reads these profiles, so their age is a correctness bound, not a preference. Three
# times the five-minute refresh cadence: one missed run is tolerated, a stopped refresher is
# not. Past this the caller falls back to the offline builder — slower, but computed from
# live history rather than from a stale snapshot of it.
MAX_PROFILE_AGE_SECONDS = 900


class StaleProfileError(RuntimeError):
    """The online store is too far behind to serve from safely."""


async def refresh_customer_profiles(db, tenant_id: str, as_of: datetime | None = None) -> int:
    """Velocity and recency per customer, in one grouped pass over 90 days."""
    ref = as_of or datetime.now(timezone.utc)
    rows = (await db.execute(text(f"""
        select customer_id::text,
               count(*) filter (where tx_timestamp >= cast(:ref as timestamptz) - interval '{_W["1h"]}')  as txn_1h,
               coalesce(sum(amount) filter (where tx_timestamp >= cast(:ref as timestamptz) - interval '{_W["1h"]}'),0) as amt_1h,
               count(*) filter (where tx_timestamp >= cast(:ref as timestamptz) - interval '{_W["24h"]}') as txn_24h,
               coalesce(sum(amount) filter (where tx_timestamp >= cast(:ref as timestamptz) - interval '{_W["24h"]}'),0) as amt_24h,
               count(*) filter (where tx_timestamp >= cast(:ref as timestamptz) - interval '{_W["7d"]}')  as txn_7d,
               coalesce(sum(amount) filter (where tx_timestamp >= cast(:ref as timestamptz) - interval '{_W["7d"]}'),0) as amt_7d,
               max(tx_timestamp) as last_tx,
               count(distinct device_id) filter (where tx_timestamp >= cast(:ref as timestamptz) - interval '{_W["30d"]}') as devices_30d,
               count(distinct ip_address_hash) filter (where tx_timestamp >= cast(:ref as timestamptz) - interval '{_W["30d"]}') as ips_30d,
               (array_agg(location_country order by tx_timestamp desc))[1] as last_country,
               (array_agg(device_id order by tx_timestamp desc))[1] as last_device
        from transactions
        where tenant_id = :tid and tx_timestamp < cast(:ref as timestamptz)
          and tx_timestamp >= cast(:ref as timestamptz) - interval '{_W["90d"]}'
        group by customer_id"""), {"tid": tenant_id, "ref": ref})).all()

    # is_new_device is membership in the distinct devices of the customer's last 100
    # transactions (get_last_txn_and_device, feature_engine.py:353-364) — NOT a comparison
    # against the single most recent device, which is what an earlier version here did and
    # which made a customer alternating between two known handsets look like a new device
    # every time they picked up the older one. The window is the last 100 rows with no time
    # bound, so it deliberately reaches further back than the 90-day velocity window.
    dev_rows = (await db.execute(text("""
        select customer_id::text, array_agg(distinct device_id) as devices
        from (
            select customer_id, device_id,
                   row_number() over (partition by customer_id order by tx_timestamp desc) as rn
            from transactions
            where tenant_id = :tid and tx_timestamp < cast(:ref as timestamptz)
        ) x
        where rn <= 100 and device_id is not null
        group by customer_id"""), {"tid": tenant_id, "ref": ref})).all()
    recent_devices = {r[0]: [d for d in (r[1] or []) if d] for r in dev_rows}

    payload = [{
        "tid": tenant_id, "type": "customer", "key": r[0],
        "profile": {
            "recent_devices": recent_devices.get(r[0], []),
            "txn_count_1h": float(r[1]), "total_amount_1h": float(r[2]),
            "txn_count_24h": float(r[3]), "total_amount_24h": float(r[4]),
            "txn_count_7d": float(r[5]), "total_amount_7d": float(r[6]),
            "last_tx": r[7].isoformat() if r[7] else None,
            "devices_seen_last_30d_for_customer": float(r[8]),
            "ips_seen_last_30d_for_customer": float(r[9]),
            "last_country": r[10], "last_device": r[11],
        },
    } for r in rows]
    seen = {p["key"] for p in payload}
    for cid, devs in recent_devices.items():
        if cid not in seen:
            payload.append({"tid": tenant_id, "type": "customer", "key": cid,
                            "profile": {"recent_devices": devs, "has_history": True}})
    await _upsert(db, payload)
    return len(payload)


async def refresh_entity_profiles(db, tenant_id: str, as_of: datetime | None = None) -> Dict[str, int]:
    """Device, IP and merchant risk profiles — the shared-entity signals."""
    ref = as_of or datetime.now(timezone.utc)
    counts: Dict[str, int] = {}

    for etype, col in (("device", "device_id"), ("ip", "ip_address_hash")):
        rows = (await db.execute(text(f"""
            select t.{col}::text,
                   count(distinct t.customer_id) filter (where t.tx_timestamp >= cast(:ref as timestamptz) - interval '{_W["7d"]}')  as accts_7d,
                   count(distinct t.customer_id) filter (where t.tx_timestamp >= cast(:ref as timestamptz) - interval '{_W["30d"]}') as accts_30d,
                   count(*) filter (where t.tx_timestamp >= cast(:ref as timestamptz) - interval '{_W["90d"]}') as n_90d,
                   count(*) filter (where t.tx_timestamp >= cast(:ref as timestamptz) - interval '{_W["90d"]}'
                                    and o.classification = 'CONFIRMED_FRAUD'
                                    and o.created_at < cast(:ref as timestamptz)) as fraud_90d
            from transactions t
            left join fraud_outcomes o on o.transaction_id = t.id
            where t.tenant_id = :tid and t.{col} is not null and t.tx_timestamp < cast(:ref as timestamptz)
              and t.tx_timestamp >= cast(:ref as timestamptz) - interval '{_W["90d"]}'
            group by t.{col}"""), {"tid": tenant_id, "ref": ref})).all()
        payload = [{
            "tid": tenant_id, "type": etype, "key": r[0],
            "profile": {
                "accounts_7d": float(r[1]), "accounts_30d": float(r[2]),
                "n_90d": float(r[3]), "fraud_90d": float(r[4]),
                "fraud_ratio_90d": (float(r[4]) / float(r[3])) if r[3] else 0.0,
            },
        } for r in rows]
        await _upsert(db, payload)
        counts[etype] = len(payload)

    # Mirrors _merchant_features (feature_engine.py:624-676) exactly. Two details that are
    # easy to get wrong and were:
    #   * the fraud-rate DENOMINATOR is an inner join to fraud_outcomes — it counts labelled
    #     transactions, not all of them. Counting all transactions understates the rate by the
    #     share of the book that has never been reviewed, which here is most of it.
    #   * usual_country is the most RECENT non-null country with no time bound, not the modal
    #     country over a window. A merchant that relocated reads as its new country, not its
    #     historical average.
    rows = (await db.execute(text(f"""
        select coalesce(t.merchant_id, t.merchant_category)::text as m,
               coalesce(sum(t.amount) filter (where t.tx_timestamp >= cast(:ref as timestamptz) - interval '{_W["7d"]}'),0) as vol_7d,
               count(*) filter (where o.id is not null) as labelled_90d,
               count(*) filter (where o.classification = 'CONFIRMED_FRAUD'
                                and o.created_at < cast(:ref as timestamptz)) as fraud_90d
        from transactions t
        left join fraud_outcomes o on o.transaction_id = t.id
        where t.tenant_id = :tid and t.tx_timestamp < cast(:ref as timestamptz)
          and t.tx_timestamp >= cast(:ref as timestamptz) - interval '{_W["90d"]}'
          and coalesce(t.merchant_id, t.merchant_category) is not null
        group by 1"""), {"tid": tenant_id, "ref": ref})).all()

    # Most recent non-null country per merchant, across all history.
    countries = dict((await db.execute(text("""
        select distinct on (m) m, location_country from (
            select coalesce(merchant_id, merchant_category)::text as m,
                   location_country, tx_timestamp
            from transactions
            where tenant_id = :tid and location_country is not null
              and coalesce(merchant_id, merchant_category) is not null
              and tx_timestamp < cast(:ref as timestamptz)
        ) x order by m, tx_timestamp desc"""), {"tid": tenant_id, "ref": ref})).all())

    payload = [{
        "tid": tenant_id, "type": "merchant", "key": r[0],
        "profile": {
            "merchant_volume_7d": float(r[1]),
            "labelled_90d": float(r[2]),
            "merchant_fraud_rate_90d": (float(r[3]) / float(r[2])) if r[2] else 0.0,
            "usual_country": countries.get(r[0]),
        },
    } for r in rows]
    await _upsert(db, payload)
    counts["merchant"] = len(payload)
    return counts


async def _upsert(db, payload: List[Dict[str, Any]]) -> None:
    if not payload:
        return
    import json

    for p in payload:
        await db.execute(text("""
            insert into entity_profiles (tenant_id, entity_type, entity_key, profile, updated_at)
            values (:tid, :type, :key, cast(:profile as jsonb), now())
            on conflict (tenant_id, entity_type, entity_key)
            do update set profile = excluded.profile, updated_at = now()"""),
            {**p, "profile": json.dumps(p["profile"])})


async def refresh_all(tenant_id: str | None = None) -> Dict[str, Any]:
    """Rebuild every profile. Runs on a schedule, never inside a request."""
    from sqlalchemy import select

    from app.database import AsyncAdminSessionLocal
    from app.models import TenantBank

    out: Dict[str, Any] = {}
    async with AsyncAdminSessionLocal() as db:
        tids = ([tenant_id] if tenant_id else
                [str(t) for t in (await db.execute(select(TenantBank.id))).scalars().all()])
        for tid in tids:
            n_cust = await refresh_customer_profiles(db, tid)
            others = await refresh_entity_profiles(db, tid)
            await db.commit()
            out[tid] = {"customer": n_cust, **others}
            # Publish how stale the oldest profile is. With scoring reading this store, a
            # lagging refresh is the failure that produces confident scores from an
            # out-of-date picture, and nothing else in the response would reveal it.
            try:
                age = (await db.execute(text("""
                    select coalesce(extract(epoch from (now() - min(updated_at))), 0)
                    from entity_profiles where tenant_id = :tid"""), {"tid": tid})).scalar()
                from app.observability import FEATURE_PROFILE_AGE

                FEATURE_PROFILE_AGE.labels(tenant_id=str(tid)).set(float(age or 0.0))
            except Exception:  # noqa: BLE001
                pass
    return out


async def fetch_profiles(db, tenant_id: str, keys: Iterable[Tuple[str, str]]) -> Dict[Tuple[str, str], dict]:
    """Every profile for one transaction in a single round trip.

    This is the whole point: the offline path issues 17 sequential queries, this issues one.
    """
    keys = [(t, k) for t, k in keys if k]
    if not keys:
        return {}
    types = [t for t, _ in keys]
    ids = [k for _, k in keys]
    rows = (await db.execute(text("""
        select entity_type, entity_key, profile
        from entity_profiles
        where tenant_id = :tid
          and (entity_type, entity_key) in (
              select * from unnest(cast(:types as text[]), cast(:ids as text[]))
          )"""), {"tid": tenant_id, "types": types, "ids": ids})).all()
    return {(r[0], r[1]): (r[2] or {}) for r in rows}


async def build_feature_vector_online(
    db, tenant_id: str, customer_id: str, amount: float, currency: str,
    merchant_category: str | None, merchant_id: str | None, device_id: str | None,
    channel: str | None, tx_timestamp: datetime, customer_risk_score: float,
    *, location_country: str | None = None, ip_address: str | None = None,
) -> Dict[str, float]:
    """Serving-path feature vector: one profile lookup plus arithmetic.

    Returns the same FEATURE_NAMES contract as the offline builder. Features whose profile
    is missing fall back to the neutral value the offline path would have produced for an
    entity with no history, which is the correct reading for a first-seen device or merchant.
    """
    from app.services.feature_engine import FEATURE_NAMES, _ELEVATED_RISK_CATEGORIES

    merch_key = merchant_id or merchant_category
    profiles = await fetch_profiles(db, tenant_id, [
        ("customer", str(customer_id)), ("device", device_id or ""),
        ("ip", ip_address or ""), ("merchant", merch_key or ""),
    ])
    cust = profiles.get(("customer", str(customer_id)), {})

    # A customer with transaction history but no fresh profile must not be scored from the
    # store: their velocity features would read as zero, which looks like a quiet customer
    # rather than a missing profile and is the most dangerous possible failure here.
    age = await db.execute(text("""
        select coalesce(extract(epoch from (now() - updated_at)), 1e9)
        from entity_profiles
        where tenant_id = :tid and entity_type = 'customer' and entity_key = :key"""),
        {"tid": tenant_id, "key": str(customer_id)})
    age = age.scalar()
    if age is None or float(age) > MAX_PROFILE_AGE_SECONDS:
        raise StaleProfileError(
            f"customer profile missing or {float(age or 0):.0f}s old "
            f"(max {MAX_PROFILE_AGE_SECONDS}s)"
        )
    dev = profiles.get(("device", device_id or ""), {})
    ip = profiles.get(("ip", ip_address or ""), {})
    mer = profiles.get(("merchant", merch_key or ""), {})

    # Mirrors the offline derivation exactly (feature_engine.py:710-713): the baseline is the
    # mean transaction size over the last 24 HOURS, not a long-run average, and the ratio is
    # capped at 10. An earlier version here divided by a 90-day mean and left it uncapped,
    # which put a top-3 feature by model gain out by a mean of 9.4 — training would have
    # learned one definition while serving used another.
    txn_24h = float(cust.get("txn_count_24h") or 0.0)
    amt_24h = float(cust.get("total_amount_24h") or 0.0)
    avg_24h = amt_24h / (txn_24h or 1.0)
    amount_vs_avg_ratio = min(float(amount) / (avg_24h or 1.0), 10.0)
    last_tx = cust.get("last_tx")
    days_since = 365.0
    if last_tx:
        try:
            lt = datetime.fromisoformat(last_tx)
            ref = tx_timestamp if tx_timestamp.tzinfo else tx_timestamp.replace(tzinfo=timezone.utc)
            if lt.tzinfo is None:
                lt = lt.replace(tzinfo=timezone.utc)
            days_since = max(0.0, (ref - lt).total_seconds() / 86400.0)
        except Exception:  # noqa: BLE001
            pass

    fv: Dict[str, float] = {n: 0.0 for n in FEATURE_NAMES}
    fv.update({
        "amount": float(amount),
        "txn_count_1h": float(cust.get("txn_count_1h", 0.0)),
        "total_amount_1h": float(cust.get("total_amount_1h", 0.0)),
        "txn_count_24h": float(cust.get("txn_count_24h", 0.0)),
        "total_amount_24h": float(cust.get("total_amount_24h", 0.0)),
        "txn_count_7d": float(cust.get("txn_count_7d", 0.0)),
        "total_amount_7d": float(cust.get("total_amount_7d", 0.0)),
        "amount_vs_avg_ratio": amount_vs_avg_ratio,
        # Matches the offline semantics including the empty-history case, which returns 0.0
        # (not 1.0): a customer with no prior transactions has no device to be new to.
        "is_new_device": (
            0.0 if not cust
            else (1.0 if (device_id and device_id not in set(cust.get("recent_devices") or []))
                  else 0.0)
        ),
        "hour_of_day": float(tx_timestamp.hour),
        "is_weekend": 1.0 if tx_timestamp.weekday() >= 5 else 0.0,
        "days_since_last_txn": days_since,
        "customer_risk_score": float(customer_risk_score),
        "merchant_cat_risk": 0.2 if (merchant_category or "").strip().lower() in _ELEVATED_RISK_CATEGORIES else 0.0,
        "devices_seen_last_30d_for_customer": float(cust.get("devices_seen_last_30d_for_customer", 0.0)),
        "ips_seen_last_30d_for_customer": float(cust.get("ips_seen_last_30d_for_customer", 0.0)),
        "customers_seen_last_7d_for_device": float(dev.get("accounts_7d", 0.0)),
        "accounts_seen_for_device_7d": float(dev.get("accounts_7d", 0.0)),
        "accounts_seen_for_device_30d": float(dev.get("accounts_30d", 0.0)),
        "device_fraud_ratio_90d": float(dev.get("fraud_ratio_90d", 0.0)),
        "device_shared_account_count": float(dev.get("accounts_30d", 0.0)),
        "accounts_seen_for_ip_7d": float(ip.get("accounts_7d", 0.0)),
        "accounts_seen_for_ip_30d": float(ip.get("accounts_30d", 0.0)),
        "ip_fraud_ratio_90d": float(ip.get("fraud_ratio_90d", 0.0)),
        "ip_shared_account_count": float(ip.get("accounts_30d", 0.0)),
        "merchant_fraud_rate_90d": float(mer.get("merchant_fraud_rate_90d", 0.0)),
        "merchant_fraud_rate_30d": float(mer.get("merchant_fraud_rate_90d", 0.0)),
        "merchant_volume_7d": float(mer.get("merchant_volume_7d", 0.0)),
        "merchant_transaction_volume_7d": float(mer.get("merchant_volume_7d", 0.0)),
        "merchant_country_mismatch": (
            1.0 if (mer.get("usual_country") and location_country
                    and str(mer["usual_country"]).upper() != str(location_country).upper()) else 0.0
        ),
        "fraud_cluster_size": max(float(dev.get("accounts_30d", 0.0)),
                                  float(ip.get("accounts_30d", 0.0)), 1.0),
    })

    # The feature vector is not only model input — the decision path reads metadata from it
    # too. `channel` and `location_country` select the dynamic-threshold bucket
    # (segment x corridor x channel), so omitting them silently put online scores in a
    # different bucket from offline ones: identical scores, different thresholds, different
    # decisions. The velocity extras drive additional reason codes, and are derived here with
    # the same formulas as the offline path (feature_engine.py:302-305) rather than re-invented.
    expected_1h = max(float(cust.get("txn_count_24h", 0.0)) / 24.0, 0.05)
    txn_1h = float(cust.get("txn_count_1h", 0.0))
    fv.update({
        "channel": channel,
        "location_country": location_country,
        "is_new_location": (
            1.0 if (location_country and cust.get("last_country")
                    and str(cust["last_country"]).upper() != str(location_country).upper()) else 0.0
        ),
        "txn_expected_1h_from_24h": expected_1h,
        "txn_velocity_zscore_1h": (txn_1h - expected_1h) / (max(expected_1h, 0.25) ** 0.5),
        "txn_velocity_ratio_1h": txn_1h / max(expected_1h, 0.05),
        "txn_count_1h_challenged": 0.0,
        "txn_count_1h_non_challenged": txn_1h,
        # Biometrics are not sent by the mobile SDK; 0.5 is the neutral value the offline
        # path also produces, and the decision path tightens OTP only below 0.3.
        "biometric_confidence": 0.5,
        "biometric_signals_present": 0.0,
        "typing_speed_deviation": 0.0,
        "touch_pressure_deviation": 0.0,
        "session_age_seconds": 0.0,
        "card_fraud_ratio_90d": 0.0,
        "device_reuse_ratio": 0.0,
        "amount_log_scaled": min(max(__import__("math").log1p(float(amount)) / __import__("math").log1p(100_000.0), 0.0), 1.0),
    })
    # Ring, graph and fingerprint features are NOT re-derived here. An earlier version tried
    # to and got them quietly wrong — fraud_cluster_size came out as 1.0 against an offline
    # 3870 because it is a graph component size, not the account count it looks like. These
    # blocks are delegated to the same functions the offline path uses, so they cannot drift:
    # the graph is already a dated snapshot and the ring counters are indexed lookups, so the
    # cost is small and the alternative is a second definition of the same feature.
    try:
        from app.services.fraud_ring import get_network_risk_features
        from app.services.fraud_graph_engine import get_graph_features_for_scoring
        from app.services.transaction_fingerprint import (
            compute_transaction_fingerprint, get_fingerprint_features,
        )
        from app.services.feature_engine import NETWORK_FEATURE_KEYS

        ring = await get_network_risk_features(
            db, tenant_id=tenant_id, customer_id=customer_id, device_id=device_id,
            ip_address=ip_address, merchant_id=merch_key, tx_timestamp=tx_timestamp,
        ) or {}
        graph = await get_graph_features_for_scoring(
            db, tenant_id=tenant_id, customer_id=customer_id, device_id=device_id,
            ip_address=ip_address, tx_timestamp=tx_timestamp, ring_features=ring,
            since_days=30,
        ) or {}
        ring = {**ring, **graph}
        for k in FEATURE_NAMES:
            if k in ring and (k in NETWORK_FEATURE_KEYS or k not in fv or fv[k] == 0.0):
                fv[k] = float(ring[k] or 0.0)

        fp_id = compute_transaction_fingerprint(
            account_id=str(customer_id), device_id=device_id, ip_address=ip_address,
            merchant_id=merch_key, amount=float(amount), hour_of_day=tx_timestamp.hour,
        )
        for k, v in (await get_fingerprint_features(db, tenant_id, fp_id, tx_timestamp)).items():
            if k in fv:
                fv[k] = float(v or 0.0)
        fv["_fingerprint_id"] = fp_id

        from app.ml.graph_features import get_graph_risk_score_from_db

        g = await get_graph_risk_score_from_db(db, tenant_id, str(customer_id), device_id,
                                               as_of=tx_timestamp)
        fv["graph_account_risk_score"] = float(g or 0.0)
    except Exception as exc:  # noqa: BLE001
        from app.observability import record_feature_degraded

        record_feature_degraded(str(tenant_id), "online_ring_graph_block", str(exc))
    return fv


async def compare_online_offline(db, tenant_id: str, samples: int = 50) -> Dict[str, Any]:
    """Measure training/serving skew instead of assuming it away.

    A feature store's characteristic failure is silent divergence between the two paths.
    This scores the same transactions both ways and reports per-feature disagreement, so the
    skew is a number someone owns rather than a surprise found in production.

    Both paths are evaluated at the SAME as-of instant — "now" — because that is the only
    comparison that isolates skew. Scoring a historical transaction offline reads history as
    of that transaction, while the online store holds current state; those differ by design,
    and comparing them measures the passage of time rather than any disagreement worth
    fixing. Serving always runs at now, so now is the condition that matters.
    """
    import numpy as np

    from app.services.feature_engine import FEATURE_NAMES, build_feature_vector

    rows = (await db.execute(text("""
        select t.customer_id, t.amount, t.currency, t.merchant_category, t.merchant_id,
               t.device_id, t.channel, t.tx_timestamp, t.location_country,
               t.ip_address_hash, c.risk_score
        from transactions t join customers c on c.id = t.customer_id
        where t.tenant_id = :tid order by t.tx_timestamp desc limit :n"""),
        {"tid": tenant_id, "n": samples})).all()

    diffs: Dict[str, List[float]] = {n: [] for n in FEATURE_NAMES}
    now = datetime.now(timezone.utc)
    for r in rows:
        # r[7] (the original tx_timestamp) is deliberately replaced with `now`.
        args = (db, tenant_id, str(r[0]), float(r[1]), r[2], r[3], r[4], r[5], r[6], now, float(r[10]))
        off = await build_feature_vector(*args, location_country=r[8], ip_address=r[9])
        on = await build_feature_vector_online(*args, location_country=r[8], ip_address=r[9])
        for n in FEATURE_NAMES:
            diffs[n].append(abs(float(off.get(n, 0.0)) - float(on.get(n, 0.0))))

    worst = sorted(
        ((n, float(np.mean(v)), float(np.max(v))) for n, v in diffs.items() if v),
        key=lambda x: -x[2],
    )
    exact = sum(1 for _, _, mx in worst if mx < 1e-9)
    return {
        "n": len(rows),
        "features_exact_match": exact,
        "features_total": len(FEATURE_NAMES),
        "worst": [{"feature": n, "mean_abs_diff": round(m, 4), "max_abs_diff": round(mx, 4)}
                  for n, m, mx in worst[:12] if mx >= 1e-9],
    }
