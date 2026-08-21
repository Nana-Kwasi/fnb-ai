"""Fraud-model validation report — the exhibit a bank's fraud manager asks for.

Given true labels and model scores (from a shadow run or a labeled holdout), this computes
the metrics a fraud team actually evaluates a vendor on — false-positive rate, detection
rate, precision, alert rate — plus a threshold sweep, calibration, an optional money-impact
estimate, and an optional champion/challenger comparison. It renders a self-contained,
shareable HTML report.

Design: pure functions over arrays, no DB, so it works on any (y_true, score) pair — the
natural output of a shadow pilot ("here are our transactions, the true outcomes, and your
model's scores"). Nothing here fabricates results; feed it real labels and it reports the
truth, whatever that is.
"""
from __future__ import annotations

import html
import math
from datetime import datetime, timezone
from typing import Any, Sequence

import numpy as np

from app.services.calibration import metrics_at_prior


def _confusion_at(y_true: np.ndarray, y_score: np.ndarray, threshold: float) -> dict[str, int]:
    pred = (y_score >= threshold).astype(int)
    tp = int(np.sum((y_true == 1) & (pred == 1)))
    fp = int(np.sum((y_true == 0) & (pred == 1)))
    tn = int(np.sum((y_true == 0) & (pred == 0)))
    fn = int(np.sum((y_true == 1) & (pred == 0)))
    return {"tp": tp, "fp": fp, "tn": tn, "fn": fn}


def _rates(cm: dict[str, int]) -> dict[str, float]:
    tp, fp, tn, fn = cm["tp"], cm["fp"], cm["tn"], cm["fn"]
    n = tp + fp + tn + fn
    pos = tp + fn
    neg = tn + fp
    detection_rate = tp / pos if pos else 0.0          # recall / TPR — % of fraud caught
    false_positive_rate = fp / neg if neg else 0.0     # % of legit wrongly flagged
    precision = tp / (tp + fp) if (tp + fp) else 0.0   # of flagged, % truly fraud
    alert_rate = (tp + fp) / n if n else 0.0           # % of all txns flagged
    specificity = tn / neg if neg else 0.0
    accuracy = (tp + tn) / n if n else 0.0
    f1 = (2 * precision * detection_rate / (precision + detection_rate)) if (precision + detection_rate) else 0.0
    return {
        "detection_rate": detection_rate,
        "false_positive_rate": false_positive_rate,
        "precision": precision,
        "alert_rate": alert_rate,
        "specificity": specificity,
        "accuracy": accuracy,
        "f1": f1,
    }


def _auc(y_true: np.ndarray, y_score: np.ndarray) -> float | None:
    if len(np.unique(y_true)) < 2:
        return None
    try:
        from sklearn.metrics import roc_auc_score

        return float(roc_auc_score(y_true, y_score))
    except Exception:
        # Rank-based AUC fallback (Mann–Whitney U) if sklearn is unavailable.
        order = np.argsort(y_score)
        ranks = np.empty_like(order, dtype=float)
        ranks[order] = np.arange(1, len(y_score) + 1)
        pos = y_true == 1
        n_pos = int(np.sum(pos))
        n_neg = len(y_true) - n_pos
        if n_pos == 0 or n_neg == 0:
            return None
        return float((np.sum(ranks[pos]) - n_pos * (n_pos + 1) / 2) / (n_pos * n_neg))


def _calibration(y_true: np.ndarray, y_score: np.ndarray, bins: int = 10) -> list[dict[str, float]]:
    """Predicted score vs actual fraud rate per score band — is a '0.8' really ~80% fraud?"""
    out: list[dict[str, float]] = []
    edges = np.linspace(0.0, 1.0, bins + 1)
    for i in range(bins):
        lo, hi = edges[i], edges[i + 1]
        mask = (y_score >= lo) & (y_score < hi) if i < bins - 1 else (y_score >= lo) & (y_score <= hi)
        n = int(np.sum(mask))
        if n == 0:
            continue
        out.append({
            "band": f"{lo:.1f}–{hi:.1f}",
            "n": n,
            "predicted": float(np.mean(y_score[mask])),
            "actual": float(np.mean(y_true[mask])),
        })
    return out


def compute_graph_validation(
    y_true: np.ndarray,
    y_score: np.ndarray,
    graph_score: np.ndarray,
    *,
    block_threshold: float,
    otp_threshold: float,
    signal_threshold: float = 0.10,
) -> dict[str, Any]:
    """What the graph signal is actually worth, in terms a bank will ask about.

    ``signal_threshold`` is what counts as the graph having something to say. It is NOT
    "> 0": the composite includes connected-component size and degree centrality, which are
    non-zero for every account that appears in the graph at all, so a > 0 test reports ~100%
    coverage and a lift of 1.00 — technically true and completely uninformative. Accounts
    with no fraud adjacency sit around 0.02–0.04 and ring members at 0.4–0.6, so a tenth
    cleanly separates "adjacent to known fraud" from "merely present in the graph".

    Feature importance says how much a model leaned on a feature; it cannot say whether the
    feature found fraud the rest of the model would have missed. Three questions matter:

      coverage  – how often does the graph have anything to say? (it needs two accounts to
                  share an entity, so on a sparse book it is silent most of the time)
      lift      – among accounts the graph flags, how much more common is fraud than base rate
      precision – of the alerts the graph drives, how many are real

    A high lift on 2% coverage is a genuinely useful niche detector; quoting only the lift
    would badly oversell it, which is why coverage is reported alongside.
    """
    yt, ys, gs = y_true, y_score, np.asarray(graph_score, dtype=float)
    n = int(yt.size)
    prevalence = float(np.mean(yt == 1)) if n else 0.0

    has_graph = gs >= signal_threshold
    n_cov = int(has_graph.sum())
    coverage = n_cov / n if n else 0.0

    fraud_with = float(np.mean(yt[has_graph] == 1)) if n_cov else 0.0
    fraud_without = float(np.mean(yt[~has_graph] == 1)) if (n - n_cov) else 0.0
    lift = (fraud_with / prevalence) if prevalence > 0 else None

    alerted = ys >= otp_threshold
    graph_alerts = alerted & has_graph
    n_graph_alerts = int(graph_alerts.sum())

    out: dict[str, Any] = {
        "coverage": coverage,
        "signal_threshold": signal_threshold,
        "n_with_graph_signal": n_cov,
        "prevalence_overall": prevalence,
        "fraud_rate_with_graph_signal": fraud_with,
        "fraud_rate_without_graph_signal": fraud_without,
        "lift_vs_base_rate": lift,
        "auc_graph_score_alone": _auc(yt, gs),
        "alerts_with_graph_signal": n_graph_alerts,
        "precision_of_graph_driven_alerts": (
            float(np.mean(yt[graph_alerts] == 1)) if n_graph_alerts else None
        ),
        "precision_of_all_alerts": (
            float(np.mean(yt[alerted] == 1)) if int(alerted.sum()) else None
        ),
        "block_threshold": block_threshold,
        "otp_threshold": otp_threshold,
    }
    # Fraud the graph flagged that the model alone would not have actioned. This is the
    # number that justifies keeping the graph at all.
    missed_by_model = (yt == 1) & (~alerted)
    out["fraud_missed_by_model_with_graph_signal"] = int((missed_by_model & has_graph).sum())
    out["fraud_missed_by_model_total"] = int(missed_by_model.sum())
    return out


def compute_validation(
    y_true: Sequence[int],
    y_score: Sequence[float],
    *,
    amounts: Sequence[float] | None = None,
    block_threshold: float = 0.80,
    otp_threshold: float = 0.55,
    challenger_score: Sequence[float] | None = None,
    graph_score: Sequence[float] | None = None,
    ring_inventory: dict[str, Any] | None = None,
    ablation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    yt = np.asarray(y_true, dtype=int)
    ys = np.clip(np.asarray(y_score, dtype=float), 0.0, 1.0)
    if yt.shape != ys.shape or yt.size == 0:
        raise ValueError("y_true and y_score must be non-empty and the same length.")

    n = int(yt.size)
    n_fraud = int(np.sum(yt == 1))
    prevalence = n_fraud / n if n else 0.0

    block_cm = _confusion_at(yt, ys, block_threshold)
    block = {**block_cm, **_rates(block_cm)}
    # "Actioned" = anything the policy would challenge or block (score >= OTP line).
    otp_cm = _confusion_at(yt, ys, otp_threshold)
    otp = {**otp_cm, **_rates(otp_cm)}

    sweep = []
    for thr in [0.30, 0.40, 0.50, 0.55, 0.60, 0.70, 0.80, 0.90, 0.95]:
        cm = _confusion_at(yt, ys, thr)
        r = _rates(cm)
        sweep.append({"threshold": thr, **{k: r[k] for k in ("detection_rate", "false_positive_rate", "precision", "alert_rate")}})

    result: dict[str, Any] = {
        "n": n,
        "n_fraud": n_fraud,
        "prevalence": prevalence,
        "auc": _auc(yt, ys),
        "block_threshold": block_threshold,
        "otp_threshold": otp_threshold,
        "at_block": block,
        "at_otp": otp,
        "threshold_sweep": sweep,
        "calibration": _calibration(yt, ys),
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }

    # Precision and alert volume restated at the base rates a bank actually runs at.
    #
    # This dataset is ~15% fraud; live card traffic is 0.05-0.3%. Detection rate and false
    # positive rate are unchanged by that gap — they are properties of the model and the
    # threshold — but precision is not, and precision is what determines whether the review
    # queue is workable. Quoting the in-sample precision to a fraud manager overstates the
    # product by roughly two orders of magnitude, so both are reported side by side and the
    # sample's own prevalence is stated next to them.
    result["at_production_prior"] = {
        "note": (
            "detection_rate and false_positive_rate are prevalence-independent and carry over "
            "unchanged; precision and alert_rate are restated at each base rate below"
        ),
        "sample_prevalence": prevalence,
        "scenarios": [
            {
                "label": label,
                **metrics_at_prior(
                    tpr=block.get("detection_rate", 0.0),
                    fpr=block.get("false_positive_rate", 0.0),
                    deploy_prior=pr,
                ),
                "alerts_per_million_transactions": round(
                    metrics_at_prior(
                        tpr=block.get("detection_rate", 0.0),
                        fpr=block.get("false_positive_rate", 0.0),
                        deploy_prior=pr,
                    )["alert_rate"] * 1_000_000
                ),
            }
            for label, pr in (
                ("low (0.05%)", 0.0005),
                ("typical (0.1%)", 0.001),
                ("elevated (0.3%)", 0.003),
            )
        ],
    }

    if amounts is not None:
        amt = np.asarray(amounts, dtype=float)
        if amt.shape == yt.shape:
            pred = (ys >= block_threshold).astype(int)
            result["money"] = {
                "currency_note": "sums are in the dataset's own units",
                "fraud_caught": float(np.sum(amt[(yt == 1) & (pred == 1)])),
                "fraud_missed": float(np.sum(amt[(yt == 1) & (pred == 0)])),
                "legit_blocked": float(np.sum(amt[(yt == 0) & (pred == 1)])),
                "total_fraud_amount": float(np.sum(amt[yt == 1])),
            }

    if graph_score is not None:
        gs = np.asarray(graph_score, dtype=float)
        if gs.shape == yt.shape:
            result["graph"] = compute_graph_validation(
                yt, ys, gs, block_threshold=block_threshold, otp_threshold=otp_threshold
            )

    # Ring inventory and ablation are supplied by the caller (they need database and
    # retraining access respectively, which this module deliberately does not have).
    if ring_inventory is not None:
        result["rings"] = ring_inventory
    if ablation is not None:
        result["ablation"] = ablation

    if challenger_score is not None:
        cs = np.clip(np.asarray(challenger_score, dtype=float), 0.0, 1.0)
        if cs.shape == yt.shape:
            ch_cm = _confusion_at(yt, cs, block_threshold)
            ch = {**ch_cm, **_rates(ch_cm)}
            result["challenger"] = {
                "at_block": ch,
                "auc": _auc(yt, cs),
                "delta": {
                    "detection_rate": block["detection_rate"] - ch["detection_rate"],
                    "false_positive_rate": block["false_positive_rate"] - ch["false_positive_rate"],
                    "precision": block["precision"] - ch["precision"],
                },
            }
    return result


def _stratified_split(y: np.ndarray, holdout_ratio: float, seed: int):
    rng = np.random.default_rng(seed)
    train_idx: list[int] = []
    hold_idx: list[int] = []
    for cls in np.unique(y):
        idx = np.where(y == cls)[0]
        rng.shuffle(idx)
        cut = int(round(len(idx) * (1 - holdout_ratio)))
        train_idx.extend(idx[:cut].tolist())
        hold_idx.extend(idx[cut:].tolist())
    rng.shuffle(train_idx)
    rng.shuffle(hold_idx)
    return np.asarray(train_idx), np.asarray(hold_idx)


def _chronological_split(timestamps: np.ndarray, holdout_ratio: float):
    """Oldest rows train, newest rows validate — the split production actually faces.

    Fraud arrives in bursts: one compromised device or card-testing run produces a cluster
    of transactions minutes apart. A random split puts some of that cluster in train and the
    rest in holdout, so the model is scored on near-duplicates of rows it was fitted on and
    the report overstates what it will do on next week's traffic. Splitting on time is the
    only version of this number a bank's model risk function will accept.
    """
    order = np.argsort(timestamps, kind="stable")
    cut = int(round(len(order) * (1 - holdout_ratio)))
    cut = max(1, min(cut, len(order) - 1))
    return order[:cut], order[cut:]


def _fit_classifier(X_tr: np.ndarray, y_tr: np.ndarray):
    try:
        import lightgbm as lgb

        clf = lgb.LGBMClassifier(n_estimators=300, learning_rate=0.05, num_leaves=31,
                                 subsample=0.9, colsample_bytree=0.9, random_state=42, verbose=-1)
        clf.fit(X_tr, y_tr)
        return (lambda X: clf.predict_proba(X)[:, 1]), "LightGBM"
    except Exception:
        from sklearn.ensemble import GradientBoostingClassifier

        clf = GradientBoostingClassifier(random_state=42)
        clf.fit(X_tr, y_tr)
        return (lambda X: clf.predict_proba(X)[:, 1]), "GradientBoosting"


def holdout_validate(
    X: Sequence[Sequence[float]],
    y: Sequence[int],
    amounts: Sequence[float] | None = None,
    *,
    timestamps: Sequence[float] | None = None,
    holdout_ratio: float = 0.20,
    seed: int = 42,
    block_threshold: float = 0.80,
    otp_threshold: float = 0.55,
) -> dict[str, Any]:
    """Honest holdout: fit a fresh model on a train split, evaluate on the unseen split.

    With ``timestamps`` the split is out-of-time (train on the past, score the future), which
    is the number a bank's model risk function will ask for. Without them it falls back to a
    stratified random split and labels itself as such in the result, because a random split
    on fraud data reports better than production will.

    Returns the ``compute_validation`` result with an added ``holdout`` block describing the
    split. Raises ValueError if there aren't enough rows / both classes.
    """
    Xa = np.asarray(X, dtype=float)
    ya = np.asarray(y, dtype=int)
    if Xa.ndim != 2 or ya.size < 40 or len(np.unique(ya)) < 2:
        raise ValueError("Need >=40 rows with both fraud and legit to run a holdout.")

    split_method = "stratified_random"
    tr = ho = None
    if timestamps is not None:
        ts = np.asarray(timestamps, dtype=float)
        if ts.shape == ya.shape and np.isfinite(ts).all():
            cand_tr, cand_ho = _chronological_split(ts, holdout_ratio)
            # An out-of-time split can land every fraud on one side of the boundary, which
            # makes AUC undefined. Only use it when both sides still carry both classes;
            # otherwise say so and fall back rather than emit a meaningless number.
            if len(np.unique(ya[cand_tr])) > 1 and len(np.unique(ya[cand_ho])) > 1:
                tr, ho = cand_tr, cand_ho
                split_method = "chronological_out_of_time"
            else:
                split_method = "stratified_random (out-of-time split left one side single-class)"
    if tr is None:
        tr, ho = _stratified_split(ya, holdout_ratio, seed)

    predict_fn, algo = _fit_classifier(Xa[tr], ya[tr])
    scores = np.clip(predict_fn(Xa[ho]), 0.0, 1.0)
    amt_ho = None
    if amounts is not None:
        ama = np.asarray(amounts, dtype=float)
        if ama.shape == ya.shape:
            amt_ho = ama[ho].tolist()
    result = compute_validation(
        ya[ho].tolist(), scores.tolist(), amounts=amt_ho,
        block_threshold=block_threshold, otp_threshold=otp_threshold,
    )
    result["holdout"] = {"algo": algo, "n_train": int(len(tr)), "n_holdout": int(len(ho)),
                         "holdout_ratio": holdout_ratio, "seed": seed,
                         "split_method": split_method}
    if split_method == "chronological_out_of_time":
        ts = np.asarray(timestamps, dtype=float)
        result["holdout"]["boundary"] = datetime.fromtimestamp(
            float(ts[tr].max()), tz=timezone.utc
        ).isoformat()
    return result


# ── HTML report ────────────────────────────────────────────────────────────────

def _pct(x: float | None) -> str:
    return "—" if x is None else f"{x * 100:.1f}%"


def _num(x: float | None) -> str:
    return "—" if x is None else f"{x:.3f}"


def _money(x: float) -> str:
    return f"{x:,.0f}"


def render_html_report(result: dict[str, Any], *, title: str = "Fraud Model — Validation Report",
                       subtitle: str = "") -> str:
    b = result["at_block"]
    bt = result["block_threshold"]
    auc = result.get("auc")
    grade = "strong" if (auc or 0) >= 0.85 else ("fair" if (auc or 0) >= 0.75 else "weak")

    def tile(label: str, value: str, hint: str = "", tone: str = "") -> str:
        return (f'<div class="tile {tone}"><div class="tl">{html.escape(label)}</div>'
                f'<div class="tv">{html.escape(value)}</div>'
                f'<div class="th">{html.escape(hint)}</div></div>')

    tiles = "".join([
        tile("Detection rate", _pct(b["detection_rate"]), "of fraud caught", "good"),
        tile("False-positive rate", _pct(b["false_positive_rate"]), "of legit wrongly flagged", "warn"),
        tile("Precision", _pct(b["precision"]), "of flagged that were truly fraud"),
        tile("Alert rate", _pct(b["alert_rate"]), "of all payments flagged"),
        tile("AUC", _num(auc), f"separation quality · {grade}"),
        tile("Fraud in sample", f'{result["n_fraud"]:,} / {result["n"]:,}', f'{_pct(result["prevalence"])} prevalence'),
    ])

    sweep_rows = "".join(
        f'<tr{" class=hl" if abs(s["threshold"] - bt) < 1e-9 else ""}>'
        f'<td class="mono">{s["threshold"]:.2f}</td><td>{_pct(s["detection_rate"])}</td>'
        f'<td>{_pct(s["false_positive_rate"])}</td><td>{_pct(s["precision"])}</td>'
        f'<td>{_pct(s["alert_rate"])}</td></tr>'
        for s in result["threshold_sweep"]
    )

    cal_rows = "".join(
        f'<tr><td class="mono">{c["band"]}</td><td>{c["n"]:,}</td>'
        f'<td>{_pct(c["predicted"])}</td><td>{_pct(c["actual"])}</td>'
        f'<td>{"✓ close" if abs(c["predicted"]-c["actual"])<=0.1 else "⚠ off"}</td></tr>'
        for c in result["calibration"]
    ) or '<tr><td colspan="5">No score bands populated.</td></tr>'

    prior_html = ""
    app = result.get("at_production_prior")
    if app and app.get("scenarios"):
        prior_rows = "".join(
            f'<tr><td class="mono">{s["label"]}</td><td>{_pct(s["precision"])}</td>'
            f'<td>{s["false_alarms_per_catch"]:.1f}</td>'
            f'<td>{s["alerts_per_million_transactions"]:,}</td></tr>'
            for s in app["scenarios"]
        )
        prior_html = f"""
        <h2>At your base rate <span class="sub">(this sample is {_pct(app["sample_prevalence"])} fraud; live card traffic is far rarer)</span></h2>
        <p class="note">Detection rate and false-positive rate above are properties of the model
        and threshold, and do not change with prevalence. Precision does. These are the same
        model and the same threshold, restated for the base rates a card portfolio actually
        sees, so the review-queue figure is the one you would staff to.</p>
        <table>
          <thead><tr><th>Fraud base rate</th><th>Precision</th><th>False alarms per fraud caught</th><th>Alerts per 1M payments</th></tr></thead>
          <tbody>{prior_rows}</tbody>
        </table>"""

    money_html = ""
    if result.get("money"):
        m = result["money"]
        money_html = f"""
        <h2>Money impact <span class="sub">(in the dataset's own units)</span></h2>
        <div class="tiles">
          {tile("Fraud $ caught", _money(m["fraud_caught"]), "stopped at block", "good")}
          {tile("Fraud $ missed", _money(m["fraud_missed"]), "got through", "warn")}
          {tile("Legit $ blocked", _money(m["legit_blocked"]), "friction on good customers")}
          {tile("Total fraud $", _money(m["total_fraud_amount"]), "in the sample")}
        </div>"""

    graph_html = ""
    g = result.get("graph")
    if g:
        lift = g.get("lift_vs_base_rate")
        lift_txt = f"{lift:.1f}×" if lift else "n/a"
        prec_g = g.get("precision_of_graph_driven_alerts")
        prec_a = g.get("precision_of_all_alerts")
        graph_html = f"""
        <h2>Graph / fraud-ring signal <span class="sub">(what the network view adds)</span></h2>
        <div class="tiles">
          {tile("Coverage", _pct(g["coverage"]), f'{g["n_with_graph_signal"]:,} of {result["n"]:,} scored were adjacent to known fraud')}
          {tile("Fraud lift", lift_txt, "vs. base rate, where the graph has a signal", "good" if (lift or 0) > 1.2 else "")}
          {tile("Graph-alert precision", _pct(prec_g), f"all alerts: {_pct(prec_a)}")}
          {tile("Graph score AUC", _num(g.get("auc_graph_score_alone")), "the signal on its own")}
        </div>
        <p class="note">Fraud rate is {_pct(g["fraud_rate_with_graph_signal"])} where the graph has a
        signal against {_pct(g["fraud_rate_without_graph_signal"])} where it does not.
        Coverage is reported next to lift on purpose: the graph needs two accounts to share a
        device, IP or phone, so on a sparse book it is silent most of the time and a lift figure
        quoted alone would overstate what it contributes.</p>"""

    rings_html = ""
    r_inv = result.get("rings")
    if r_inv:
        by_pri = r_inv.get("by_priority") or {}
        pri_rows = "".join(
            f"<tr><td>{k}</td><td>{v}</td></tr>" for k, v in by_pri.items()
        )
        rings_html = f"""
        <h2>Fraud rings surfaced <span class="sub">(cases an investigator can open)</span></h2>
        <div class="tiles">
          {tile("Ring cases", f'{r_inv.get("cases", 0):,}', f'merged from {r_inv.get("raw_rings", 0):,} detected rings')}
          {tile("Accounts involved", f'{r_inv.get("accounts_involved", 0):,}', "across all cases")}
          {tile("Confirmed-fraud accounts", f'{r_inv.get("confirmed_fraud_accounts", 0):,}', "already proven, inside rings")}
          {tile("Value in rings", _money(r_inv.get("total_amount", 0.0)), "transacted by ring members")}
        </div>
        <div class="tablewrap"><table>
          <thead><tr><th>Priority</th><th>Cases</th></tr></thead>
          <tbody>{pri_rows}</tbody>
        </table></div>"""

    ablation_html = ""
    ab = result.get("ablation")
    if ab:
        rows = "".join(
            f"<tr><td>{k}</td><td>{_num(v.get('auc'))}</td>"
            f"<td>{'' if v.get('delta_auc') is None else format(v['delta_auc'], '+.4f')}</td></tr>"
            for k, v in ab.items()
        )
        ablation_html = f"""
        <h2>Feature-block ablation <span class="sub">(what each block is worth)</span></h2>
        <div class="tablewrap"><table>
          <thead><tr><th>Model</th><th>AUC</th><th>vs. full model</th></tr></thead>
          <tbody>{rows}</tbody>
        </table></div>
        <p class="note">Each row retrains with that block of features neutralised, everything
        else held identical. This is the only honest answer to "what does the graph buy you?" —
        feature importance is relative within one model and cannot answer it.</p>"""

    challenger_html = ""
    if result.get("challenger"):
        ch = result["challenger"]
        d = ch["delta"]
        def darrow(v: float, good_up: bool) -> str:
            if abs(v) < 1e-9:
                return '<span class="flat">±0.0pp</span>'
            better = (v > 0) == good_up
            cls = "up" if better else "down"
            sign = "+" if v > 0 else ""
            return f'<span class="{cls}">{sign}{v*100:.1f}pp</span>'
        challenger_html = f"""
        <h2>Champion vs. challenger <span class="sub">(this model minus the baseline, at block)</span></h2>
        <div class="tablewrap"><table>
          <thead><tr><th>Metric</th><th>This model</th><th>Baseline</th><th>Difference</th></tr></thead>
          <tbody>
            <tr><td>Detection rate</td><td>{_pct(ch["at_block"]["detection_rate"])}</td><td>—</td><td>{darrow(d["detection_rate"], True)}</td></tr>
            <tr><td>False-positive rate</td><td>{_pct(ch["at_block"]["false_positive_rate"])}</td><td>—</td><td>{darrow(d["false_positive_rate"], False)}</td></tr>
            <tr><td>Precision</td><td>{_pct(ch["at_block"]["precision"])}</td><td>—</td><td>{darrow(d["precision"], True)}</td></tr>
          </tbody>
        </table></div>"""

    cm = f'TP {b["tp"]:,} · FP {b["fp"]:,} · TN {b["tn"]:,} · FN {b["fn"]:,}'
    gen = result["generated_at"][:19].replace("T", " ") + " UTC"
    sub = html.escape(subtitle) if subtitle else f"Evaluated at block threshold {bt:.2f} · {result['n']:,} payments"

    return f"""<!doctype html><html><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>{html.escape(title)}</title>
<style>
:root{{--bg:#f5f7fa;--surface:#fff;--surface2:#eef2f7;--ink:#152234;--soft:#4a5b70;--faint:#7e8ea3;--line:#dce3ec;--accent:#125e7a;--accentbg:#d9eaf0;--good:#146c43;--goodbg:#dcf1e5;--warn:#9a4a12;--warnbg:#f6e7d6;--crit:#a82f22;--mono:ui-monospace,Menlo,Consolas,monospace;--sans:ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}}
@media(prefers-color-scheme:dark){{:root{{--bg:#0b1017;--surface:#111926;--surface2:#16202e;--ink:#dce5f0;--soft:#9db0c6;--faint:#69798f;--line:#222e3d;--accent:#3fb6d6;--accentbg:#0f2c37;--good:#5ccf90;--goodbg:#10271b;--warn:#e0a662;--warnbg:#2a1e10;--crit:#ef8472}}}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--ink);font-family:var(--sans);line-height:1.55;-webkit-font-smoothing:antialiased}}
.wrap{{max-width:900px;margin:0 auto;padding:32px clamp(16px,4vw,36px) 70px}}
.eyebrow{{font-family:var(--mono);font-size:12px;letter-spacing:.15em;text-transform:uppercase;color:var(--accent);margin:0 0 8px}}
h1{{font-size:clamp(24px,4vw,34px);margin:0 0 6px;letter-spacing:-.02em}}
.meta{{color:var(--faint);font-size:13px;font-family:var(--mono);margin:0 0 26px}}
h2{{font-size:19px;margin:34px 0 12px;letter-spacing:-.01em}} h2 .sub{{font-weight:400;color:var(--faint);font-size:13px}}
.tiles{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}}
.tile{{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:15px 16px}}
.tile.good .tv{{color:var(--good)}} .tile.warn .tv{{color:var(--warn)}}
.tl{{font-family:var(--mono);font-size:10.5px;letter-spacing:.06em;text-transform:uppercase;color:var(--faint)}}
.tv{{font-size:26px;font-weight:700;margin:5px 0 2px;font-variant-numeric:tabular-nums}}
.th{{font-size:12px;color:var(--soft)}}
.tablewrap{{overflow-x:auto;border:1px solid var(--line);border-radius:12px;margin:6px 0}}
table{{border-collapse:collapse;width:100%;font-size:13.5px;background:var(--surface);min-width:460px}}
th{{text-align:left;font-family:var(--mono);font-size:11px;letter-spacing:.05em;text-transform:uppercase;color:var(--faint);padding:10px 13px;border-bottom:1px solid var(--line);background:var(--surface2)}}
td{{padding:10px 13px;border-bottom:1px solid var(--line);font-variant-numeric:tabular-nums}}
tr:last-child td{{border-bottom:none}} tr.hl td{{background:var(--accentbg);font-weight:600}}
.mono{{font-family:var(--mono)}}
.up{{color:var(--good);font-weight:600}} .down{{color:var(--crit);font-weight:600}} .flat{{color:var(--faint)}}
.callout{{border-left:3px solid var(--accent);background:var(--accentbg);border-radius:0 10px 10px 0;padding:12px 16px;margin:18px 0;font-size:13.5px}}
.cm{{font-family:var(--mono);font-size:12.5px;color:var(--soft);margin-top:8px}}
footer{{margin-top:40px;padding-top:18px;border-top:1px solid var(--line);color:var(--faint);font-size:12px}}
</style></head><body><div class="wrap">
<p class="eyebrow">Model validation · fraud</p>
<h1>{html.escape(title)}</h1>
<p class="meta">{sub} · generated {gen}</p>

<h2>Headline metrics <span class="sub">at the block threshold ({bt:.2f})</span></h2>
<div class="tiles">{tiles}</div>
<p class="cm">Confusion at block: {cm}</p>
<div class="callout"><b>How to read it:</b> <b>detection rate</b> is the share of real fraud you catch; <b>false-positive rate</b> is the share of good payments you wrongly flag. Tuning the block threshold trades one against the other — the sweep below shows every operating point.</div>

<h2>Operating points <span class="sub">(every threshold, so you can pick the trade-off)</span></h2>
<div class="tablewrap"><table>
<thead><tr><th>Threshold</th><th>Detection</th><th>False-positive</th><th>Precision</th><th>Alert rate</th></tr></thead>
<tbody>{sweep_rows}</tbody></table></div>
{prior_html}

<h2>Calibration <span class="sub">(does a score of 0.8 really mean ~80% fraud?)</span></h2>
<div class="tablewrap"><table>
<thead><tr><th>Score band</th><th>Count</th><th>Predicted</th><th>Actual fraud</th><th>Match</th></tr></thead>
<tbody>{cal_rows}</tbody></table></div>
{graph_html}
{rings_html}
{ablation_html}
{challenger_html}
{money_html}

<footer>Generated by the BankAI validation framework from supplied labels and scores. This report reflects the dataset provided — it is a measurement, not a guarantee. Not a compliance attestation.</footer>
</div></body></html>"""
