"""HTML validation report for the care intent model (multi-class).

Renders the output of ``care_upload_eval.evaluate_care_upload`` — overall accuracy, per-intent
precision/recall/F1, and the most-confused intent pairs — into a shareable report, mirroring
the fraud validation report. Multi-class metrics, so no AUC/false-positive-rate here.
"""
from __future__ import annotations

import html
from datetime import datetime, timezone
from typing import Any


def _pct(x: float | None) -> str:
    return "—" if x is None else f"{x * 100:.1f}%"


def _macro_weighted_f1(per_intent: list[dict[str, Any]]) -> tuple[float, float]:
    if not per_intent:
        return 0.0, 0.0
    macro = sum(p["f1"] for p in per_intent) / len(per_intent)
    total_support = sum(p["support"] for p in per_intent) or 1
    weighted = sum(p["f1"] * p["support"] for p in per_intent) / total_support
    return macro, weighted


def _top_confusions(confusion: dict[str, Any], top: int = 6) -> list[dict[str, Any]]:
    labels = confusion.get("labels") or []
    matrix = confusion.get("matrix") or []
    pairs = []
    for i, row in enumerate(matrix):
        for j, count in enumerate(row):
            if i != j and count > 0:
                pairs.append({"true": labels[i], "pred": labels[j], "count": int(count)})
    pairs.sort(key=lambda p: p["count"], reverse=True)
    return pairs[:top]


def _care_breakdown(y_true: list[str], y_pred: list[str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    from sklearn.metrics import precision_recall_fscore_support

    labels = sorted(set(y_true) | set(y_pred))
    p, r, f1, support = precision_recall_fscore_support(y_true, y_pred, labels=labels, average=None, zero_division=0)
    per_intent = [{"intent": str(labels[i]), "precision": float(p[i]), "recall": float(r[i]),
                   "f1": float(f1[i]), "support": int(support[i])} for i in range(len(labels))]
    idx = {lab: i for i, lab in enumerate(labels)}
    matrix = [[0 for _ in labels] for _ in labels]
    for t, pr in zip(y_true, y_pred):
        matrix[idx[str(t)]][idx[str(pr)]] += 1
    return per_intent, {"labels": labels, "matrix": matrix}


def holdout_care_validate(examples: list[tuple[str, str]], *, holdout_ratio: float = 0.20,
                          seed: int = 42) -> dict[str, Any]:
    """Honest holdout for the intent model: train a fresh classifier on 80% of the labeled
    messages, measure on the unseen 20%. Returns the same shape as evaluate_care_upload so the
    renderer is shared. Trains the same TF-IDF(char) + LogisticRegression pipeline as production.
    """
    import numpy as np
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import Pipeline

    pairs = [(str(t).strip(), str(i).strip()) for t, i in examples if str(t).strip() and str(i).strip()]
    if len(pairs) < 30 or len({i for _, i in pairs}) < 2:
        raise ValueError("Need >=30 messages across at least 2 intents for a care holdout.")

    texts = [t for t, _ in pairs]
    intents = [i for _, i in pairs]
    rng = np.random.default_rng(seed)
    tr_idx: list[int] = []
    ho_idx: list[int] = []
    for lab in sorted(set(intents)):
        idx = [k for k, v in enumerate(intents) if v == lab]
        rng.shuffle(idx)
        cut = max(1, int(round(len(idx) * (1 - holdout_ratio)))) if len(idx) > 1 else 1
        tr_idx.extend(idx[:cut])
        ho_idx.extend(idx[cut:] if len(idx) > 1 else [])
    if not ho_idx:
        raise ValueError("Not enough per-intent examples to hold any out.")

    pipe = Pipeline([
        ("tfidf", TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), max_features=20000, min_df=1)),
        ("clf", LogisticRegression(max_iter=500, C=0.5)),
    ])
    pipe.fit([texts[k] for k in tr_idx], [intents[k] for k in tr_idx])
    y_true = [intents[k] for k in ho_idx]
    y_pred = [str(v) for v in pipe.predict([texts[k] for k in ho_idx])]
    acc = float(sum(1 for a, b in zip(y_true, y_pred) if a == b) / len(y_true))
    per_intent, confusion = _care_breakdown(y_true, y_pred)
    return {
        "accuracy": acc,
        "n_scored": len(y_true),
        "n_skipped": len(examples) - len(pairs),
        "per_intent": per_intent,
        "confusion": confusion,
        "holdout": {"n_train": len(tr_idx), "n_holdout": len(ho_idx)},
    }


def render_care_html_report(result: dict[str, Any], *, title: str = "Care Model — Validation Report",
                            subtitle: str = "") -> str:
    acc = float(result.get("accuracy") or 0.0)
    per_intent = result.get("per_intent") or []
    macro_f1, weighted_f1 = _macro_weighted_f1(per_intent)
    n = int(result.get("n_scored") or 0)
    skipped = int(result.get("n_skipped") or 0)
    confusions = _top_confusions(result.get("confusion") or {})
    grade = "strong" if acc >= 0.90 else ("fair" if acc >= 0.75 else "weak")

    def tile(label: str, value: str, hint: str = "", tone: str = "") -> str:
        return (f'<div class="tile {tone}"><div class="tl">{html.escape(label)}</div>'
                f'<div class="tv">{html.escape(value)}</div><div class="th">{html.escape(hint)}</div></div>')

    tiles = "".join([
        tile("Accuracy", _pct(acc), f"of intents correct · {grade}", "good"),
        tile("Macro F1", f"{macro_f1:.3f}", "avg across intents (fair to rare ones)"),
        tile("Weighted F1", f"{weighted_f1:.3f}", "weighted by how common each intent is"),
        tile("Intents", str(len(per_intent)), "distinct intents evaluated"),
        tile("Holdout size", f"{n:,}", "unseen messages scored"),
        tile("Skipped", f"{skipped:,}", "rows without text/intent"),
    ])

    pi_rows = "".join(
        f'<tr><td class="mono">{html.escape(str(p["intent"]))}</td>'
        f'<td>{_pct(p["precision"])}</td><td>{_pct(p["recall"])}</td>'
        f'<td class="{"good" if p["f1"]>=0.8 else ("warn" if p["f1"]>=0.5 else "bad")}">{p["f1"]:.3f}</td>'
        f'<td>{p["support"]:,}</td></tr>'
        for p in sorted(per_intent, key=lambda x: x["support"], reverse=True)
    ) or '<tr><td colspan="5">No intents evaluated.</td></tr>'

    conf_rows = "".join(
        f'<tr><td class="mono">{html.escape(str(c["true"]))}</td>'
        f'<td class="mono">{html.escape(str(c["pred"]))}</td><td>{c["count"]:,}</td></tr>'
        for c in confusions
    ) or '<tr><td colspan="3">No confusions — every prediction matched.</td></tr>'

    gen = datetime.now(timezone.utc).isoformat()[:19].replace("T", " ") + " UTC"
    sub = html.escape(subtitle) if subtitle else f"Evaluated on {n:,} held-out messages"

    return f"""<!doctype html><html><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>{html.escape(title)}</title>
<style>
:root{{--bg:#f5f7fa;--surface:#fff;--surface2:#eef2f7;--ink:#152234;--soft:#4a5b70;--faint:#7e8ea3;--line:#dce3ec;--accent:#125e7a;--accentbg:#d9eaf0;--good:#146c43;--goodbg:#dcf1e5;--warn:#9a4a12;--bad:#a82f22;--mono:ui-monospace,Menlo,Consolas,monospace;--sans:ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}}
@media(prefers-color-scheme:dark){{:root{{--bg:#0b1017;--surface:#111926;--surface2:#16202e;--ink:#dce5f0;--soft:#9db0c6;--faint:#69798f;--line:#222e3d;--accent:#3fb6d6;--accentbg:#0f2c37;--good:#5ccf90;--goodbg:#10271b;--warn:#e0a662;--bad:#ef8472}}}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--ink);font-family:var(--sans);line-height:1.55;-webkit-font-smoothing:antialiased}}
.wrap{{max-width:900px;margin:0 auto;padding:32px clamp(16px,4vw,36px) 70px}}
.eyebrow{{font-family:var(--mono);font-size:12px;letter-spacing:.15em;text-transform:uppercase;color:var(--accent);margin:0 0 8px}}
h1{{font-size:clamp(24px,4vw,34px);margin:0 0 6px;letter-spacing:-.02em}}
.meta{{color:var(--faint);font-size:13px;font-family:var(--mono);margin:0 0 26px}}
h2{{font-size:19px;margin:32px 0 12px;letter-spacing:-.01em}} h2 .sub{{font-weight:400;color:var(--faint);font-size:13px}}
.tiles{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}}
.tile{{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:15px 16px}}
.tile.good .tv{{color:var(--good)}}
.tl{{font-family:var(--mono);font-size:10.5px;letter-spacing:.06em;text-transform:uppercase;color:var(--faint)}}
.tv{{font-size:26px;font-weight:700;margin:5px 0 2px;font-variant-numeric:tabular-nums}} .th{{font-size:12px;color:var(--soft)}}
.tablewrap{{overflow-x:auto;border:1px solid var(--line);border-radius:12px;margin:6px 0}}
table{{border-collapse:collapse;width:100%;font-size:13.5px;background:var(--surface);min-width:440px}}
th{{text-align:left;font-family:var(--mono);font-size:11px;letter-spacing:.05em;text-transform:uppercase;color:var(--faint);padding:10px 13px;border-bottom:1px solid var(--line);background:var(--surface2)}}
td{{padding:10px 13px;border-bottom:1px solid var(--line);font-variant-numeric:tabular-nums}} tr:last-child td{{border-bottom:none}}
.mono{{font-family:var(--mono)}} td.good{{color:var(--good);font-weight:600}} td.warn{{color:var(--warn);font-weight:600}} td.bad{{color:var(--bad);font-weight:600}}
.callout{{border-left:3px solid var(--accent);background:var(--accentbg);border-radius:0 10px 10px 0;padding:12px 16px;margin:18px 0;font-size:13.5px}}
footer{{margin-top:40px;padding-top:18px;border-top:1px solid var(--line);color:var(--faint);font-size:12px}}
</style></head><body><div class="wrap">
<p class="eyebrow">Model validation · customer care</p>
<h1>{html.escape(title)}</h1>
<p class="meta">{sub} · generated {gen}</p>

<h2>Headline metrics <span class="sub">on held-out messages the model never saw</span></h2>
<div class="tiles">{tiles}</div>
<div class="callout"><b>How to read it:</b> <b>accuracy</b> is the share of messages routed to the right intent. <b>Macro F1</b> averages performance across intents equally (so a rarely-asked intent counts as much as a common one); <b>weighted F1</b> weights by how often each intent actually occurs.</div>

<h2>Per-intent breakdown <span class="sub">(which topics it handles well, which need more training data)</span></h2>
<div class="tablewrap"><table>
<thead><tr><th>Intent</th><th>Precision</th><th>Recall</th><th>F1</th><th>Examples</th></tr></thead>
<tbody>{pi_rows}</tbody></table></div>

<h2>Most-confused intents <span class="sub">(where it mixes topics up — the retraining targets)</span></h2>
<div class="tablewrap"><table>
<thead><tr><th>True intent</th><th>Mistaken for</th><th>Times</th></tr></thead>
<tbody>{conf_rows}</tbody></table></div>

<footer>Generated by the BankAI validation framework on a held-out split. This report reflects the dataset provided — it is a measurement, not a guarantee. Not a compliance attestation.</footer>
</div></body></html>"""
