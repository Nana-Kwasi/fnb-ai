"""
Graph-based account risk features for fraud detection.

This is graph feature engineering, NOT a neural network. There is no model here and
nothing is learned: NetworkX builds a graph of accounts and the entities they share, and
the signals below are computed from its structure by fixed arithmetic with hand-chosen
weights. Describe it that way externally — a reviewer who opens this file should find
exactly what the documentation claims.

For each account node:

  - Peer fraud ratio      (what share of accounts sharing my device/IP are known fraud?)
  - Weighted fraud proximity  (how many hops to the nearest confirmed fraud?)
  - Connected component size and its fraud density  (ring membership)
  - Degree centrality     (how connected is this account?)

combined into a single 0.0–1.0 composite, ``graph_account_risk_score``.

Upgrade path to a real GNN: these features are a reasonable stand-in for what GraphSAGE
or a GAT would learn over the same graph, without the PyTorch Geometric dependency or the
training and serving cost. Replacing compute_account_graph_risk() with GNN inference is
the natural next step, and only at that point does the term "GNN" become accurate.

Usage:
    from app.ml.graph_features import get_graph_risk_score_from_db
"""
from __future__ import annotations

import math
import time
from typing import Any, Dict, List, Tuple

import networkx as nx

# In-memory graph cache.
# key: "tenant_id|as_of_date" → (graph, fraud_set, built_at)
#
# The as-of date is part of the key because the graph must reflect only what was knowable
# at the moment being scored. Training walks history in chronological order, so at most a
# couple of dates are live at once; the capacity is generous enough that a run doesn't
# thrash while still bounding memory.
_GRAPH_CACHE: Dict[str, Tuple[nx.Graph, set, float]] = {}
_GRAPH_TTL_SECONDS = 3600  # only meaningful for today's graph; history is immutable
_GRAPH_CACHE_MAX = 256

# How far back the graph looks. Long enough that a ring operating over several weeks stays
# connected, short enough that a device legitimately changing hands eventually drops out.
_GRAPH_WINDOW_DAYS = 30


def _quantise(ref):
    """Snap an as-of instant down to its date boundary.

    This is what makes a snapshot reproducible. With an exact instant, a worker building at
    10:00 and another at 14:00 both cache under the same date key but from different windows,
    so the same account could score differently depending on which worker answered. Snapping
    down means any worker building a given date produces an identical graph.

    Snapping DOWN rather than up is deliberate: rounding up would pull in transactions that
    occurred after the one being scored, which is the leak that was fixed in the point-in-time
    work. The cost is that same-day edges only appear in tomorrow's graph — a ring that forms
    and cashes out inside one day is invisible to the graph until the next build. The exact-time
    entity features (device_fraud_ratio_90d and friends) still cover that window, and a
    slow-moving 30-day structural signal is the wrong tool for intraday detection anyway.
    """
    return ref.replace(hour=0, minute=0, second=0, microsecond=0)

# Not a truncation limit — the query is aggregated so there is nothing to truncate. This is
# the point at which an in-process NetworkX graph stops being the right tool and the build
# should move to a materialised store; crossing it logs an error rather than degrading quietly.
_MAX_GRAPH_EDGES = 2_000_000


def build_transaction_graph(
    edges: List[Tuple[str, str, float]],  # (node_a, node_b, weight)
    fraud_nodes: set[str],
) -> nx.Graph:
    """
    Build a weighted undirected transaction graph.

    Nodes represent accounts/devices/IPs (prefixed: 'acct:X', 'dev:X', 'ip:X').
    Edges represent co-occurrence (shared device, shared IP, P2P transfer).
    """
    G = nx.Graph()
    for a, b, w in edges:
        if G.has_edge(a, b):
            G[a][b]["weight"] = G[a][b]["weight"] + w
        else:
            G.add_edge(a, b, weight=w)
    nx.set_node_attributes(G, {n: {"is_fraud": n in fraud_nodes} for n in G.nodes()})
    return G


# An entity shared by more accounts than this is treated as infrastructure, not evidence:
# a carrier NAT IP or a shared branch terminal links thousands of unrelated customers, so
# counting them as "peers" would swamp the ratio with noise and make the walk quadratic.
_MAX_ENTITY_DEGREE = 100


def _peer_accounts(G: nx.Graph, node: str) -> set:
    """Accounts this one is connected to: directly by a transfer, or via a shared entity.

    The graph used to be strictly bipartite — accounts touched only dev:/ip: nodes — so a
    peer was always exactly two hops away. Transfer edges broke that assumption: an account's
    direct neighbour may now be another account. Walking only two hops would have skipped
    precisely the counterparties that transfer edges were added to expose, so both cases are
    handled explicitly rather than relying on the old shape.

    Hub entities above _MAX_ENTITY_DEGREE are skipped as infrastructure. That cut-off is not
    applied to transfer edges: an account receiving from very many others is a funnel, which
    is the signal itself, not noise to be filtered out.
    """
    peers: set = set()
    for nbr in G.neighbors(node):
        if nbr.startswith("acct:"):
            peers.add(nbr)          # direct counterparty
            continue
        if G.degree(nbr) > _MAX_ENTITY_DEGREE:
            continue
        for acct in G.neighbors(nbr):
            if acct != node and acct.startswith("acct:"):
                peers.add(acct)
    peers.discard(node)
    return peers


def _fraud_neighbor_ratio(G: nx.Graph, node: str, fraud_set: set) -> float:
    """Fraction of this account's peer accounts that are confirmed fraud.

    Previously this counted *direct* neighbours, which in a bipartite account↔entity graph
    are always dev:/ip: nodes. The fraud set holds only acct: nodes, so the intersection was
    empty by construction and this term — the heaviest at 0.40 of the composite — returned
    0.0 for every account ever scored, capping the score at 0.60 instead of 1.0.

    Measuring over peer accounts is also the question an investigator actually asks: of the
    people sharing this handset or address, how many are known fraudsters?
    """
    if node not in G:
        return 0.0
    peers = _peer_accounts(G, node)
    if not peers:
        return 0.0
    return sum(1 for p in peers if p in fraud_set) / len(peers)


def _weighted_fraud_proximity(G: nx.Graph, node: str, fraud_set: set, max_hops: int = 3) -> float:
    """
    Guilt-by-association score: weighted sum of inverse-distance to fraud nodes.
    Score = sum(1 / hop_distance) for all fraud nodes reachable within max_hops.
    Capped at 1.0.
    """
    if node not in G or not fraud_set:
        return 0.0
    total = 0.0
    visited = {node}
    frontier = {node}
    for hop in range(1, max_hops + 1):
        next_frontier = set()
        for n in frontier:
            for nb in G.neighbors(n):
                if nb not in visited:
                    next_frontier.add(nb)
                    visited.add(nb)
                    if nb in fraud_set:
                        total += 1.0 / hop
        frontier = next_frontier
        if not frontier:
            break
    return min(1.0, total)


def _connected_component_fraud_density(G: nx.Graph, node: str, fraud_set: set) -> Tuple[int, float]:
    """Size of the connected component containing this node and fraction that are fraud."""
    if node not in G:
        return 1, 0.0
    component = nx.node_connected_component(G, node)
    size = len(component)
    fraud_in_component = sum(1 for n in component if n in fraud_set)
    density = fraud_in_component / size if size > 0 else 0.0
    return size, density


def compute_account_graph_risk(
    G: nx.Graph,
    fraud_set: set,
    account_node: str,
) -> Dict[str, float]:
    """
    Compute graph-structure risk features for a single account node.

    Returns:
        graph_account_risk_score  – composite 0.0–1.0 risk score
        graph_fraud_neighbor_ratio
        graph_fraud_proximity
        graph_component_size      – log-scaled
        graph_component_fraud_density
        graph_degree_centrality
    """
    if account_node not in G:
        return {
            "graph_account_risk_score": 0.0,
            "graph_fraud_neighbor_ratio": 0.0,
            "graph_fraud_proximity": 0.0,
            "graph_component_size": 0.0,
            "graph_component_fraud_density": 0.0,
            "graph_degree_centrality": 0.0,
        }

    fraud_neighbor_ratio = _fraud_neighbor_ratio(G, account_node, fraud_set)
    fraud_proximity = _weighted_fraud_proximity(G, account_node, fraud_set)
    component_size, component_fraud_density = _connected_component_fraud_density(G, account_node, fraud_set)
    degree = G.degree(account_node)
    max_possible_degree = max(len(G) - 1, 1)
    degree_centrality = degree / max_possible_degree

    # Log-scale component size: 1 node → 0.0, 100 nodes → ~0.5, 10000 → ~1.0
    log_component = min(1.0, math.log1p(component_size) / math.log1p(10000))

    # Composite risk: heavily weight direct fraud neighbours and proximity
    composite = (
        0.40 * fraud_neighbor_ratio
        + 0.30 * fraud_proximity
        + 0.15 * component_fraud_density
        + 0.10 * log_component
        + 0.05 * degree_centrality
    )

    return {
        "graph_account_risk_score": round(min(1.0, composite), 5),
        "graph_fraud_neighbor_ratio": round(fraud_neighbor_ratio, 5),
        "graph_fraud_proximity": round(fraud_proximity, 5),
        "graph_component_size": round(log_component, 5),
        "graph_component_fraud_density": round(component_fraud_density, 5),
        "graph_degree_centrality": round(degree_centrality, 5),
    }


async def _load_snapshot(db, tenant_id: str, ref):
    """Return (graph, fraud_set) from the shared snapshot for this tenant/date, or None."""
    try:
        from sqlalchemy import select, and_
        from app.models import GraphSnapshot

        row = (await db.execute(
            select(GraphSnapshot).where(
                and_(
                    GraphSnapshot.tenant_id == tenant_id,
                    GraphSnapshot.as_of_date == ref,
                    GraphSnapshot.window_days == _GRAPH_WINDOW_DAYS,
                )
            )
        )).scalars().first()
        if row is None:
            return None
        edges = [(a, b, float(w)) for a, b, w in (row.edges or [])]
        fraud = set(row.fraud_nodes or [])
        return build_transaction_graph(edges, fraud), fraud
    except Exception:  # noqa: BLE001 - a missing/unreadable snapshot just means "build it"
        return None


# Above this many edges the snapshot is not written. Persisting it means serialising every
# edge into one JSONB value inside the scoring request, and the row stays locked until that
# request finishes — so on a large book the write is both slow in itself and a barrier that
# every other scoring request queues behind. One tenant here produced 131,903 edges and
# scoring stopped responding entirely: each request rebuilt the same graph, tried to insert
# it, and blocked on the uncommitted row from the request before it.
#
# The in-process cache still serves the rebuilt graph (measured at 1.1s cold, 0.01s warm), so
# skipping the write costs one rebuild per process rather than a stalled endpoint. A graph
# this size wants a background job writing it, not a customer's payment waiting on it.
_MAX_PERSISTED_EDGES = 20_000


async def _save_snapshot(db, tenant_id: str, ref, edges, fraud_nodes, G) -> None:
    """Persist a freshly built graph so other workers reuse it instead of rebuilding.

    Best-effort: a snapshot that fails to save costs a rebuild, never a request. Concurrent
    builders race on the unique (tenant, as_of_date) key and the loser simply rolls back —
    both produced an identical graph, so which one wins does not matter.
    """
    if len(edges) > _MAX_PERSISTED_EDGES:
        try:
            from app.observability import get_logger

            get_logger(__name__).info(
                "graph_snapshot_skipped_too_large",
                tenant_id=str(tenant_id), edges=len(edges), cap=_MAX_PERSISTED_EDGES,
            )
        except Exception:  # noqa: BLE001
            pass
        return
    try:
        from sqlalchemy import select, and_
        from app.models import GraphSnapshot

        # Inside a SAVEPOINT, so "best-effort" is actually true.
        #
        # Catching the exception is not enough on Postgres: a failed statement aborts the whole
        # surrounding transaction, and every later query in that request fails with "current
        # transaction is aborted" no matter who caught what. That is how a caching optimisation
        # turned into a 500 on the customer's fraud score. A nested transaction gives this write
        # its own scope to roll back, leaving the caller's transaction usable.
        async with db.begin_nested():
            exists = (await db.execute(
                select(GraphSnapshot.id).where(
                    and_(GraphSnapshot.tenant_id == tenant_id, GraphSnapshot.as_of_date == ref)
                )
            )).first()
            if exists:
                return
            db.add(GraphSnapshot(
                tenant_id=tenant_id,
                as_of_date=ref,
                window_days=_GRAPH_WINDOW_DAYS,
                edges=[[a, b, w] for a, b, w in edges],
                fraud_nodes=sorted(fraud_nodes),
                node_count=G.number_of_nodes(),
                edge_count=G.number_of_edges(),
            ))
            await db.flush()
    except Exception as exc:  # noqa: BLE001
        try:
            from app.observability import get_logger

            get_logger(__name__).warning(
                "graph_snapshot_save_failed", tenant_id=str(tenant_id), error=str(exc)[:200]
            )
        except Exception:  # noqa: BLE001
            pass


def _as_naive_utc(dt):
    """Normalise to naive UTC so point-in-time comparisons never mix aware and naive."""
    if dt is None:
        return None
    if dt.tzinfo is not None:
        from datetime import timezone as _tz

        return dt.astimezone(_tz.utc).replace(tzinfo=None)
    return dt


async def get_graph_risk_score_from_db(
    db,
    tenant_id: str,
    customer_id: str,
    device_id: str | None = None,
    as_of=None,
) -> float:
    """
    Retrieve or compute the graph-based risk score for a customer, as of a point in time.

    ``as_of`` is the timestamp of the transaction being scored, and it is what keeps this
    feature honest. Without it the graph was always built from "the last 30 days from now"
    with "fraud confirmed as of now", so a training row from months ago received a score
    derived from fraud confirmed long after it — the model learning from its own future.
    Live scoring is unaffected (as_of is the incoming transaction's timestamp, i.e. now),
    but training now sees only what was knowable at each transaction's moment.

    Falls back to 0.0 (neutral) on any error.
    """
    try:
        from sqlalchemy import select, and_
        from app.models import Transaction, FraudOutcome, Customer
        from datetime import datetime, timedelta

        # Quantise first: everything downstream (window, cache key, stored snapshot) keys off
        # the same date boundary, which is what makes two workers agree.
        ref = _quantise(_as_naive_utc(as_of) or datetime.utcnow())
        cache_key = f"{tenant_id}|{ref.date().isoformat()}"
        cache_entry = _GRAPH_CACHE.get(cache_key)
        now = time.time()
        # A graph for a past date can never change, so it never expires. Only today's
        # graph carries a TTL, because new transactions keep arriving into it.
        is_today = ref.date() >= datetime.utcnow().date()
        stale = cache_entry is not None and is_today and (now - cache_entry[2]) > _GRAPH_TTL_SECONDS

        if cache_entry is None or stale:
            # Rebuild the graph from the window *preceding* the moment being scored.
            since = ref - timedelta(days=_GRAPH_WINDOW_DAYS)
            from sqlalchemy import func

            # Aggregate in the database. The graph is defined by DISTINCT (account, entity)
            # pairs, not by transactions, so pulling raw rows was doing an order of magnitude
            # more work than the result needed — 30,135 rows for a graph of 2,947 pairs on this
            # tenant — and the LIMIT 50_000 that guarded it had no ORDER BY, so once a tenant
            # crossed it the query would silently return an arbitrary subset and the same
            # account could score differently between two builds. count(*) is kept as the edge
            # weight so the graph is identical to what the row-by-row version produced.
            dev_rows = (await db.execute(
                select(
                    Transaction.customer_id,
                    Transaction.device_id,
                    func.count().label("n"),
                ).where(
                    and_(
                        Transaction.tenant_id == tenant_id,
                        Transaction.tx_timestamp >= since,
                        Transaction.tx_timestamp < ref,
                        Transaction.device_id.isnot(None),
                    )
                ).group_by(Transaction.customer_id, Transaction.device_id)
            )).all()
            ip_rows = (await db.execute(
                select(
                    Transaction.customer_id,
                    Transaction.ip_address_hash,
                    func.count().label("n"),
                ).where(
                    and_(
                        Transaction.tenant_id == tenant_id,
                        Transaction.tx_timestamp >= since,
                        Transaction.tx_timestamp < ref,
                        Transaction.ip_address_hash.isnot(None),
                    )
                ).group_by(Transaction.customer_id, Transaction.ip_address_hash)
            )).all()
            active_rows = (await db.execute(
                select(Transaction.customer_id).where(
                    and_(
                        Transaction.tenant_id == tenant_id,
                        Transaction.tx_timestamp >= since,
                        Transaction.tx_timestamp < ref,
                    )
                ).group_by(Transaction.customer_id)
            )).all()
            # Account-to-account transfers: the direct ring signal. Unlike a shared device or
            # IP, this needs no infrastructure mistake by the fraudster — the money movement
            # that defines a mule network is itself the evidence.
            p2p_rows = (await db.execute(
                select(
                    Transaction.customer_id,
                    Transaction.counterparty_customer_id,
                    func.count().label("n"),
                ).where(
                    and_(
                        Transaction.tenant_id == tenant_id,
                        Transaction.tx_timestamp >= since,
                        Transaction.tx_timestamp < ref,
                        Transaction.counterparty_customer_id.isnot(None),
                        Transaction.counterparty_customer_id != Transaction.customer_id,
                    )
                ).group_by(Transaction.customer_id, Transaction.counterparty_customer_id)
            )).all()
            # External counterparties become their own node type: several accounts paying one
            # outside reference is a funnel even when the destination is off this bank's book.
            ext_rows = (await db.execute(
                select(
                    Transaction.customer_id,
                    Transaction.counterparty_ref,
                    func.count().label("n"),
                ).where(
                    and_(
                        Transaction.tenant_id == tenant_id,
                        Transaction.tx_timestamp >= since,
                        Transaction.tx_timestamp < ref,
                        Transaction.counterparty_ref.isnot(None),
                        Transaction.counterparty_customer_id.is_(None),
                    )
                ).group_by(Transaction.customer_id, Transaction.counterparty_ref)
            )).all()

            fraud_result = await db.execute(
                select(Transaction.customer_id).join(
                    FraudOutcome, FraudOutcome.transaction_id == Transaction.id
                ).where(
                    and_(
                        Transaction.tenant_id == tenant_id,
                        FraudOutcome.classification == "CONFIRMED_FRAUD",
                        Transaction.tx_timestamp >= since,
                        Transaction.tx_timestamp < ref,
                        # The verdict itself must predate the moment being scored: fraud
                        # confirmed days later was not knowable at decision time. Median
                        # confirmation lag in this data is ~12 days, so without this the
                        # fraud set is largely built from the future.
                        FraudOutcome.created_at < ref,
                    )
                )
            )
            fraud_customers = {f"acct:{str(r[0])}" for r in fraud_result.all()}

            edges: List[Tuple[str, str, float]] = []
            active_accounts = {str(r[0]) for r in active_rows}
            for cust_id, dev_id, n in dev_rows:
                edges.append((f"acct:{str(cust_id)}", f"dev:{dev_id}", float(n)))
            for cust_id, ip_hash, n in ip_rows:
                edges.append((f"acct:{str(cust_id)}", f"ip:{ip_hash}", 0.5 * float(n)))
            # Weighted above device (1.0): sending money to an account is a deliberate act,
            # while sharing a handset can be a household or a resold phone.
            for cust_id, cp_id, n in p2p_rows:
                edges.append((f"acct:{str(cust_id)}", f"acct:{str(cp_id)}", 1.5 * float(n)))
            # Named cp_ref, not ref: `ref` is the quantised as-of date this whole build keys
            # off, and binding it here left the snapshot save comparing a timestamp column to
            # a counterparty string. That failed the statement, which aborted the surrounding
            # transaction, which turned the customer's fraud score into a 500.
            for cust_id, cp_ref, n in ext_rows:
                edges.append((f"acct:{str(cust_id)}", f"ext:{cp_ref}", 0.75 * float(n)))

            # Loud rather than silent if a tenant's graph ever gets genuinely large. The old
            # LIMIT quietly returned a partial graph; a partial graph produces confident,
            # wrong risk scores, so this says so instead of hiding it.
            if len(edges) > _MAX_GRAPH_EDGES:
                from app.observability import get_logger

                get_logger(__name__).error(
                    "graph_edge_budget_exceeded",
                    tenant_id=str(tenant_id),
                    edges=len(edges),
                    budget=_MAX_GRAPH_EDGES,
                    window_days=_GRAPH_WINDOW_DAYS,
                    detail="graph is larger than the in-process budget; move it to a "
                           "materialised store or shorten the window",
                )

            # Registered contact number. A ring that buys a handset each but registers the
            # accounts against one number is invisible to a device/IP-only graph, and a
            # shared registered number is stronger evidence of a controlled account than a
            # shared IP (which can be a household or a café). Weighted between the two.
            if active_accounts:
                phone_rows = (await db.execute(
                    select(Customer.id, Customer.phone_hash).where(
                        and_(
                            Customer.tenant_id == tenant_id,
                            Customer.id.in_(active_accounts),
                            Customer.phone_hash.isnot(None),
                        )
                    )
                )).all()
                for cust_id, ph in phone_rows:
                    if ph:
                        edges.append((f"acct:{str(cust_id)}", f"phone:{ph}", 0.75))

            G = build_transaction_graph(edges, fraud_customers)
            # Publish it so the next worker reads rather than rebuilds, and so the graph a
            # decision was made against can be reconstructed later.
            await _save_snapshot(db, tenant_id, ref, edges, fraud_customers, G)
            _GRAPH_CACHE[cache_key] = (G, fraud_customers, now)
            # Bound memory: evict the least recently built entry.
            if len(_GRAPH_CACHE) > _GRAPH_CACHE_MAX:
                oldest = min(_GRAPH_CACHE, key=lambda k: _GRAPH_CACHE[k][2])
                _GRAPH_CACHE.pop(oldest, None)
        else:
            G, fraud_customers, _ = cache_entry

        account_node = f"acct:{str(customer_id)}"
        result = compute_account_graph_risk(G, fraud_customers, account_node)
        return result["graph_account_risk_score"]

    except Exception as exc:  # noqa: BLE001 - degrade, never break scoring
        # None means "could not be computed", which is NOT the same as 0.0 meaning "this
        # account has no graph risk". Returning 0.0 here made a total graph outage look
        # exactly like a clean book. The caller decides the fallback value and records it.
        from app.observability import record_feature_degraded

        record_feature_degraded(tenant_id, "graph_account_risk_score", str(exc))
        return None


def build_training_graph_features(
    edges: List[Tuple[str, str, float]],
    fraud_nodes: set[str],
    target_nodes: List[str],
) -> Dict[str, Dict[str, float]]:
    """
    Batch-compute graph features for a list of nodes during training.
    Returns: {node_id: {feature_name: value, ...}}
    """
    G = build_transaction_graph(edges, fraud_nodes)
    return {node: compute_account_graph_risk(G, fraud_nodes, node) for node in target_nodes}


async def refresh_graph_snapshots(as_of=None) -> Dict[str, Any]:
    """Build today's graph snapshot for every active tenant, ahead of any request.

    Run on a schedule so the graph is never built inside a customer's request: the first
    scorer of the day would otherwise pay the build, and — worse, before snapshots existed —
    each worker paid it separately and got a slightly different graph.
    """
    from datetime import datetime

    from sqlalchemy import select, text

    from app.database import AsyncAdminSessionLocal
    from app.models import TenantBank

    ref = _quantise(_as_naive_utc(as_of) or datetime.utcnow())
    built, skipped, failed = 0, 0, 0
    async with AsyncAdminSessionLocal() as db:
        tenant_ids = [str(t) for t in (await db.execute(select(TenantBank.id))).scalars().all()]
        for tid in tenant_ids:
            try:
                if await _load_snapshot(db, tid, ref) is not None:
                    skipped += 1
                    continue
                seed = (await db.execute(
                    text("select customer_id from transactions where tenant_id=:t limit 1"),
                    {"t": tid},
                )).scalar()
                if seed is None:
                    skipped += 1
                    continue
                await get_graph_risk_score_from_db(db, tid, str(seed), None, as_of=ref)
                await db.commit()
                built += 1
            except Exception as exc:  # noqa: BLE001 - one tenant must not stop the rest
                failed += 1
                from app.observability import get_logger

                get_logger(__name__).error(
                    "graph_snapshot_refresh_failed", tenant_id=tid, error=str(exc)[:300]
                )
    return {"as_of": ref.date().isoformat(), "built": built, "skipped": skipped, "failed": failed}


def invalidate_tenant_graph(tenant_id: str) -> None:
    """Drop every cached as-of graph for a tenant (keys are 'tenant_id|date')."""
    prefix = f"{tenant_id}|"
    for key in [k for k in _GRAPH_CACHE if k.startswith(prefix) or k == str(tenant_id)]:
        _GRAPH_CACHE.pop(key, None)


def _shortest_hops_to_fraud(G: nx.Graph, node: str, fraud_set: set, max_hops: int = 6) -> int | None:
    """Hop count from this account to the nearest confirmed-fraud account, or None."""
    if node not in G or not fraud_set:
        return None
    visited = {node}
    frontier = {node}
    for hop in range(1, max_hops + 1):
        nxt = set()
        for n in frontier:
            for nb in G.neighbors(n):
                if nb in visited:
                    continue
                visited.add(nb)
                nxt.add(nb)
                if nb in fraud_set:
                    return hop
        frontier = nxt
        if not frontier:
            break
    return None


def explain_account_graph_risk(
    G: nx.Graph,
    fraud_set: set,
    account_node: str,
    max_entities: int = 5,
) -> Dict[str, Any]:
    """Why this account carries graph risk, in terms an investigator can act on.

    "Account connected to a high-risk transaction network" tells an analyst nothing they can
    work: it names no entity, no counterparty and no distance. This returns the underlying
    evidence — which shared device/IP/phone, how many accounts sit on it, how many of those
    are confirmed fraud, and how many hops away the nearest confirmed fraud is.

    Investigator-facing only. It necessarily describes OTHER customers' accounts, so it must
    never reach a customer-facing response.
    """
    empty: Dict[str, Any] = {
        "peer_account_count": 0,
        "fraud_peer_count": 0,
        "hops_to_nearest_fraud": None,
        "shared_entities": [],
    }
    if account_node not in G:
        return empty

    peers = _peer_accounts(G, account_node)
    shared = []
    counterparties: list[str] = []
    for entity in G.neighbors(account_node):
        degree = G.degree(entity)
        if entity.startswith("acct:"):
            counterparties.append(entity)
            continue
        if degree <= 1:
            continue  # not shared with anyone; no evidence value
        kind, _, ident = entity.partition(":")
        accounts_on_entity = [n for n in G.neighbors(entity) if n.startswith("acct:")]
        fraud_on_entity = [n for n in accounts_on_entity if n in fraud_set]
        shared.append({
            "type": kind,                      # dev | ip | phone
            "identifier": ident,
            "accounts_sharing": len(accounts_on_entity),
            "confirmed_fraud_accounts": len(fraud_on_entity),
            # Above the hub cut-off this entity is treated as infrastructure and excluded
            # from the risk computation; surfacing it explains why it did not contribute.
            "treated_as_infrastructure": degree > _MAX_ENTITY_DEGREE,
        })
    # Transfer counterparties are summarised as one entry rather than one per account. A
    # collector with ten feeders would otherwise produce ten rows of "1 account" each, which
    # buries the very pattern — money converging on one account — that they evidence.
    if counterparties:
        fraud_cp = [c for c in counterparties if c in fraud_set]
        shared.append({
            "type": "transfer_counterparties",
            "identifier": f"{len(counterparties)} account(s)",
            "accounts_sharing": len(counterparties),
            "confirmed_fraud_accounts": len(fraud_cp),
            "treated_as_infrastructure": False,
            "counterparty_ids": [c[5:] for c in counterparties[:20]],
        })

    # Most incriminating first: confirmed fraud on the entity, then breadth of sharing.
    shared.sort(key=lambda e: (-e["confirmed_fraud_accounts"], -e["accounts_sharing"]))

    return {
        "peer_account_count": len(peers),
        "fraud_peer_count": sum(1 for p in peers if p in fraud_set),
        "hops_to_nearest_fraud": _shortest_hops_to_fraud(G, account_node, fraud_set),
        "shared_entities": shared[:max_entities],
    }


async def get_graph_evidence_from_db(
    db,
    tenant_id: str,
    customer_id: str,
    as_of=None,
) -> Dict[str, Any]:
    """Investigator evidence for an account, reusing the same as-of graph used for scoring.

    Returns an empty structure on any failure — evidence is a convenience for an analyst and
    must never be able to break a scoring response.
    """
    try:
        from datetime import datetime

        # Quantise first: everything downstream (window, cache key, stored snapshot) keys off
        # the same date boundary, which is what makes two workers agree.
        ref = _quantise(_as_naive_utc(as_of) or datetime.utcnow())
        cache_key = f"{tenant_id}|{ref.date().isoformat()}"
        entry = _GRAPH_CACHE.get(cache_key)
        if entry is None:
            # Build it via the scoring path so both see an identical graph.
            await get_graph_risk_score_from_db(db, tenant_id, customer_id, None, as_of=as_of)
            entry = _GRAPH_CACHE.get(cache_key)
        if entry is None:
            return {"peer_account_count": 0, "fraud_peer_count": 0,
                    "hops_to_nearest_fraud": None, "shared_entities": []}
        G, fraud_set, _ = entry
        return explain_account_graph_risk(G, fraud_set, f"acct:{customer_id}")
    except Exception as exc:  # noqa: BLE001
        from app.observability import record_feature_degraded

        record_feature_degraded(tenant_id, "graph_evidence", str(exc))
        return {"peer_account_count": 0, "fraud_peer_count": 0,
                "hops_to_nearest_fraud": None, "shared_entities": []}
