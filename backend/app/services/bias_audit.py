"""Bias / fairness audit for the fraud model.

Fraud models don't take protected attributes directly, but they can still be *unfair* by
proxy — systematically over-blocking legitimate customers in a country, channel, or amount
band. This audit slices the model's decisions and errors across those segments and flags
disparities, so a bank can show the model treats groups even-handedly.

Honest holdout: trains on 80%, measures the unseen 20%, then breaks it down by segment.
"""
from __future__ import annotations

import html
from datetime import datetime, timezone
from typing import Any, Sequence

import numpy as np

_MIN_GROUP = 15          # a group needs this many rows to be judged
_MIN_LEGIT = 10          # this many legit rows before we trust its false-positive rate
_DISPARATE_IMPACT = 0.80  # the "80% rule" — approval-rate ratio floor
_FPR_RATIO_FLAG = 2.0     # flag if a group's false-positive rate is >2x the best group's


def _amount_band(a: float) -> str:
    if a < 100:
        return "under 100"
    if a < 1000:
        return "100–999"
    return "1,000+"


def _group_metrics(y_true: np.ndarray, pred: np.ndarray) -> dict[str, Any]:
    tp = int(np.sum((y_true == 1) & (pred == 1)))
    fp = int(np.sum((y_true == 0) & (pred == 1)))
    tn = int(np.sum((y_true == 0) & (pred == 0)))
    fn = int(np.sum((y_true == 1) & (pred == 0)))
    n = tp + fp + tn + fn
    fraud = tp + fn
    legit = tn + fp
    return {
        "n": n,
        "fraud": fraud,
        "legit": legit,
        "prevalence": fraud / n if n else 0.0,
        "alert_rate": (tp + fp) / n if n else 0.0,
        "approval_rate": (tn + fn) / n if n else 0.0,  # not flagged
        "false_positive_rate": (fp / legit) if legit else None,
        "detection_rate": (tp / fraud) if fraud else None,
        "precision": (tp / (tp + fp)) if (tp + fp) else None,
    }


def _audit_dimension(name: str, values: Sequence[str], y_true: np.ndarray, pred: np.ndarray) -> dict[str, Any]:
    groups: dict[str, dict[str, Any]] = {}
    for g in sorted(set(values)):
        mask = np.asarray([v == g for v in values])
        groups[g] = _group_metrics(y_true[mask], pred[mask])

    judged = {g: m for g, m in groups.items() if m["n"] >= _MIN_GROUP}
    flags: list[str] = []
    di_ratio = None
    if len(judged) >= 2:
        approvals = {g: m["approval_rate"] for g, m in judged.items()}
        hi = max(approvals.values()) or 1.0
        lo = min(approvals.values())
        di_ratio = lo / hi if hi else None
        if di_ratio is not None and di_ratio < _DISPARATE_IMPACT:
            worst = min(approvals, key=approvals.get)
            flags.append(f"Disparate impact: '{worst}' is approved far less often (ratio {di_ratio:.2f} < 0.80).")

        fprs = {g: m["false_positive_rate"] for g, m in judged.items()
                if m["false_positive_rate"] is not None and m["legit"] >= _MIN_LEGIT}
        if len(fprs) >= 2:
            best = min(v for v in fprs.values()) or 1e-9
            for g, v in fprs.items():
                if best > 0 and v / best >= _FPR_RATIO_FLAG:
                    flags.append(f"'{g}' has a {v/best:.1f}× higher false-positive rate than the fairest group.")
    return {
        "dimension": name,
        "groups": groups,
        "disparate_impact_ratio": di_ratio,
        "flags": flags,
        "verdict": "review" if flags else ("ok" if len(judged) >= 2 else "insufficient_data"),
    }


def holdout_bias_audit(
    X: Sequence[Sequence[float]],
    y: Sequence[int],
    segments: Sequence[dict[str, Any]],
    *,
    block_threshold: float = 0.80,
    holdout_ratio: float = 0.20,
    seed: int = 42,
) -> dict[str, Any]:
    from app.services.fraud_validation import _stratified_split, _fit_classifier

    Xa = np.asarray(X, dtype=float)
    ya = np.asarray(y, dtype=int)
    if Xa.ndim != 2 or ya.size < 60 or len(np.unique(ya)) < 2:
        raise ValueError("Need >=60 rows with both classes for a fairness audit.")
    tr, ho = _stratified_split(ya, holdout_ratio, seed)
    predict_fn, algo = _fit_classifier(Xa[tr], ya[tr])
    scores = np.clip(predict_fn(Xa[ho]), 0.0, 1.0)
    pred = (scores >= block_threshold).astype(int)
    y_ho = ya[ho]
    seg_ho = [segments[i] for i in ho.tolist()]

    dims = {
        "Country": [s.get("country", "UNKNOWN") for s in seg_ho],
        "Channel": [s.get("channel", "UNKNOWN") for s in seg_ho],
        "Amount band": [_amount_band(float(s.get("amount", 0.0))) for s in seg_ho],
        "Merchant category": [s.get("merchant_category", "UNKNOWN") for s in seg_ho],
    }
    results = [_audit_dimension(name, vals, y_ho, pred) for name, vals in dims.items()]
    total_flags = sum(len(r["flags"]) for r in results)
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "algo": algo,
        "n_holdout": int(len(ho)),
        "block_threshold": block_threshold,
        "dimensions": results,
        "total_flags": total_flags,
        "overall_verdict": "review" if total_flags else "even-handed",
    }


# ── HTML report ──────────────────────────────────────────────────────────────

def _pct(x: Any) -> str:
    try:
        return "—" if x is None else f"{float(x) * 100:.1f}%"
    except (TypeError, ValueError):
        return "—"


def render_bias_html_report(result: dict[str, Any], *, title: str = "Fraud Model — Fairness Audit",
                            subtitle: str = "") -> str:
    verdict = result["overall_verdict"]
    v_tone = "warn" if verdict == "review" else "good"
    gen = result["generated_at"][:19].replace("T", " ") + " UTC"
    sub = html.escape(subtitle) if subtitle else f"{result['n_holdout']:,} held-out payments, block threshold {result['block_threshold']:.2f}"

    dim_blocks = []
    for d in result["dimensions"]:
        rows = "".join(
            f'<tr class="{"faint" if m["n"] < 15 else ""}"><td>{html.escape(str(g))}</td>'
            f'<td>{m["n"]:,}</td><td>{_pct(m["prevalence"])}</td>'
            f'<td>{_pct(m["approval_rate"])}</td><td>{_pct(m["false_positive_rate"])}</td>'
            f'<td>{_pct(m["detection_rate"])}</td></tr>'
            for g, m in sorted(d["groups"].items(), key=lambda kv: kv[1]["n"], reverse=True)
        )
        di = d.get("disparate_impact_ratio")
        di_txt = "—" if di is None else f"{di:.2f}"
        badge = ('<span class="badge review">review</span>' if d["verdict"] == "review"
                 else ('<span class="badge ok">even-handed</span>' if d["verdict"] == "ok"
                       else '<span class="badge faintb">insufficient data</span>'))
        flags = ("".join(f'<li>{html.escape(f)}</li>' for f in d["flags"])) if d["flags"] else ""
        flags_html = f'<ul class="flags">{flags}</ul>' if flags else ""
        dim_blocks.append(f"""<section>
          <h2>{html.escape(d['dimension'])} {badge} <span class="di">approval-parity ratio: {di_txt}</span></h2>
          <div class="tablewrap"><table>
            <thead><tr><th>Group</th><th>Count</th><th>Fraud</th><th>Approved</th><th>False-positive</th><th>Detection</th></tr></thead>
            <tbody>{rows}</tbody></table></div>
          {flags_html}
        </section>""")

    return f"""<!doctype html><html><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>{html.escape(title)}</title>
<style>
:root{{--bg:#f5f7fa;--surface:#fff;--surface2:#eef2f7;--ink:#152234;--soft:#4a5b70;--faint:#7e8ea3;--line:#dce3ec;--accent:#125e7a;--accentbg:#d9eaf0;--good:#146c43;--goodbg:#dcf1e5;--warn:#9a4a12;--warnbg:#f6e7d6;--mono:ui-monospace,Menlo,Consolas,monospace;--sans:ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}}
@media(prefers-color-scheme:dark){{:root{{--bg:#0b1017;--surface:#111926;--surface2:#16202e;--ink:#dce5f0;--soft:#9db0c6;--faint:#69798f;--line:#222e3d;--accent:#3fb6d6;--accentbg:#0f2c37;--good:#5ccf90;--goodbg:#10271b;--warn:#e0a662;--warnbg:#2a1e10}}}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--ink);font-family:var(--sans);line-height:1.55;-webkit-font-smoothing:antialiased}}
.wrap{{max-width:860px;margin:0 auto;padding:34px clamp(16px,4vw,40px) 70px}}
.eyebrow{{font-family:var(--mono);font-size:12px;letter-spacing:.15em;text-transform:uppercase;color:var(--accent);margin:0 0 8px}}
h1{{font-size:clamp(24px,4vw,34px);margin:0 0 6px;letter-spacing:-.02em}}
.meta{{color:var(--faint);font-size:13px;font-family:var(--mono);margin:0 0 18px}}
.verdict{{border-radius:12px;padding:14px 18px;margin:0 0 8px;font-size:15px;border:1px solid var(--line)}}
.verdict.good{{background:var(--goodbg)}} .verdict.warn{{background:var(--warnbg)}}
section{{padding:20px 0;border-top:1px solid var(--line)}}
h2{{font-size:17px;margin:0 0 10px;display:flex;gap:10px;align-items:center;flex-wrap:wrap}}
.di{{font-family:var(--mono);font-size:12px;color:var(--faint);font-weight:400}}
.badge{{font-family:var(--mono);font-size:11px;padding:2px 8px;border-radius:6px}} .badge.ok{{color:var(--good);background:var(--goodbg)}} .badge.review{{color:var(--warn);background:var(--warnbg)}} .badge.faintb{{color:var(--faint);background:var(--surface2)}}
.tablewrap{{overflow-x:auto;border:1px solid var(--line);border-radius:11px}}
table{{border-collapse:collapse;width:100%;font-size:13.5px;background:var(--surface);min-width:520px}}
th{{text-align:left;font-family:var(--mono);font-size:11px;text-transform:uppercase;color:var(--faint);padding:9px 13px;border-bottom:1px solid var(--line);background:var(--surface2)}}
td{{padding:9px 13px;border-bottom:1px solid var(--line);font-variant-numeric:tabular-nums}} tr:last-child td{{border-bottom:none}} tr.faint td{{color:var(--faint)}}
ul.flags{{margin:10px 0 0;padding-left:20px}} ul.flags li{{margin:5px 0;color:var(--warn);font-size:13.5px}}
.callout{{border-left:3px solid var(--accent);background:var(--accentbg);border-radius:0 10px 10px 0;padding:12px 16px;margin:16px 0;font-size:13.5px}}
footer{{margin-top:34px;padding-top:16px;border-top:1px solid var(--line);color:var(--faint);font-size:12px}}
</style></head><body><div class="wrap">
<p class="eyebrow">Fairness audit · fraud</p>
<h1>{html.escape(title)}</h1>
<p class="meta">{sub} · generated {gen}</p>
<div class="verdict {v_tone}"><b>Overall: {"⚠ review needed" if verdict=="review" else "✓ even-handed"}</b> — {result['total_flags']} disparit{"y" if result['total_flags']==1 else "ies"} flagged across {len(result['dimensions'])} dimensions.</div>
<div class="callout"><b>How to read it:</b> we check each segment for two fairness problems — <b>disparate impact</b> (a group approved much less often; the "80% rule" wants the approval-parity ratio ≥ 0.80) and <b>unequal error rates</b> (a group with a much higher false-positive rate bears more friction). Groups with fewer than 15 rows are shown greyed and not judged.</div>
{"".join(dim_blocks)}
<footer>Generated by the BankAI fairness audit on a held-out split. Fraud data carries no protected attributes directly; this audit checks for unfairness by proxy (geography, channel, amount, merchant). A measurement on this dataset — not a legal fairness certification.</footer>
</div></body></html>"""
