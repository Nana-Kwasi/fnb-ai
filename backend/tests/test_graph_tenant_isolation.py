"""Tenant isolation for the graph feature cache.

Everything else reaches the database through the ORM under row-level security, which binds
tenant scoping at the database. The graph builder is the one path that runs its own raw
selects and caches the result in a module-level dict, so its isolation rests entirely on
the tenant_id predicate and the cache key being right. That is worth asserting explicitly
rather than assuming: a single leaked node would put one bank's account into another
bank's risk score.

Run:  PYTHONPATH=. ./.venv/bin/python -m pytest tests/test_graph_tenant_isolation.py
(or execute this file directly, which works without pytest installed)
"""
import asyncio
from sqlalchemy import text

from app.database import AsyncAdminSessionLocal
from app.ml.graph_features import (
    _GRAPH_CACHE,
    get_graph_risk_score_from_db,
    invalidate_tenant_graph,
)

async def _tenants(s, limit=3):
    """Tenants that have transactions, each with an as-of date where they actually have one.

    Anchoring every tenant to one fixed date produced empty graphs for tenants whose data
    sits in a different period, which made the isolation assertions pass vacuously. Each
    tenant is anchored to its own most recent transaction so every graph is non-empty.
    """
    rows = (await s.execute(text(
        "select id, name from tenant_banks order by name"))).all()
    out = []
    for tid, name in rows:
        latest = (await s.execute(text(
            "select max(tx_timestamp) from transactions where tenant_id=:t"), {"t": tid})).scalar()
        if latest:
            out.append((str(tid), name, latest))
        if len(out) >= limit:
            break
    return out


async def _accounts_of(s, tenant_id):
    return {str(r) for r in (await s.execute(text(
        "select distinct customer_id from transactions where tenant_id=:t"),
        {"t": tenant_id})).scalars().all()}


async def run():
    failures = []
    async with AsyncAdminSessionLocal() as s:
        tenants = await _tenants(s)
        assert len(tenants) >= 2, "need at least two tenants with transactions"

        graphs = {}
        for tid, name, as_of in tenants:
            invalidate_tenant_graph(tid)
            seed = next(iter(await _accounts_of(s, tid)))
            await get_graph_risk_score_from_db(s, tid, seed, None, as_of=as_of)
            key = f"{tid}|{as_of.date().isoformat()}"
            if key not in _GRAPH_CACHE:
                failures.append(f"{name}: no graph cached under {key}")
                continue
            G, fraud_set, _ = _GRAPH_CACHE[key]
            if G.number_of_nodes() == 0:
                failures.append(f"{name}: empty graph — isolation assertions would be vacuous")
                continue
            graphs[tid] = (name, G, fraud_set)
            print(f"  {name:32} {G.number_of_nodes():>6,} nodes  {len(fraud_set):>4} fraud"
                  f"   as_of {as_of:%Y-%m-%d}")

        # 1. Every account node in a tenant's graph belongs to that tenant.
        for tid, (name, G, fraud_set) in graphs.items():
            own = await _accounts_of(s, tid)
            foreign = [n for n in G.nodes
                       if n.startswith("acct:") and n[5:] not in own]
            if foreign:
                failures.append(f"{name}: {len(foreign)} foreign account nodes, e.g. {foreign[:3]}")
            stray = [n for n in fraud_set if n[5:] not in own]
            if stray:
                failures.append(f"{name}: {len(stray)} foreign fraud nodes, e.g. {stray[:3]}")

        # 2. No account node appears in two tenants' graphs.
        ids = list(graphs)
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                a, b = graphs[ids[i]], graphs[ids[j]]
                shared = ({n for n in a[1].nodes if n.startswith("acct:")} &
                          {n for n in b[1].nodes if n.startswith("acct:")})
                if shared:
                    failures.append(f"{a[0]} and {b[0]} share {len(shared)} account nodes")

        # 3. Cache keys are namespaced by tenant, so one tenant's entry cannot be served
        #    to another even if the as-of date matches.
        for tid, (name, _, _) in graphs.items():
            if not any(k.startswith(f"{tid}|") for k in _GRAPH_CACHE):
                failures.append(f"{name}: cache key not namespaced by tenant")

        # 4. Invalidating one tenant leaves the others intact.
        victim = ids[0]
        invalidate_tenant_graph(victim)
        if any(k.startswith(f"{victim}|") for k in _GRAPH_CACHE):
            failures.append(f"{graphs[victim][0]}: invalidate left entries behind")
        for other in ids[1:]:
            if not any(k.startswith(f"{other}|") for k in _GRAPH_CACHE):
                failures.append(f"{graphs[other][0]}: wrongly evicted by another tenant's invalidate")

    if failures:
        for f in failures:
            print("FAIL:", f)
        raise AssertionError(f"{len(failures)} tenant isolation failure(s)")
    print("\nOK — graphs are tenant-isolated (no foreign nodes, no overlap, keys namespaced,"
          " invalidation scoped)")


def test_graph_tenant_isolation():
    asyncio.run(run())


if __name__ == "__main__":
    asyncio.run(run())
