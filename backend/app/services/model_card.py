"""Model card generator — the governance document a bank's model-risk committee reads.

Assembles a structured model card for the fraud model from real sources: the feature set,
the model architecture, live holdout performance, top features by importance, calibration,
lineage, plus the standard governance sections (intended use, limitations, monitoring,
fairness, sign-off). Produces both a JSON (machine-readable) and a polished HTML document.

Nothing here is invented — performance comes from a real holdout run, features from the
trained model, lineage from the registry. Sections we can't fill (independent validation,
sign-offs) are marked "pending" rather than faked.
"""
from __future__ import annotations

import html
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Stable grouping of the 56 features (matches the system guide).
FEATURE_GROUPS: dict[str, int] = {
    "Amount & spend": 3, "Velocity / frequency": 10, "Time": 2, "Device": 8, "IP address": 6,
    "Identity (card/email/phone)": 4, "Merchant": 7, "Customer": 1, "Fingerprint": 3,
    "Network / graph (ring)": 5, "Geo / travel": 2, "Behavioral biometrics": 5,
}


def _load_top_features(model_dir: Path, top: int = 10) -> list[dict[str, Any]]:
    fp = model_dir / "feature_importances.json"
    if not fp.exists():
        return []
    try:
        data = json.loads(fp.read_text(encoding="utf-8"))
    except Exception:
        return []
    items: list[tuple[str, float]] = []
    if isinstance(data, list):
        for d in data:
            if isinstance(d, dict) and "feature" in d:
                items.append((str(d["feature"]), float(d.get("importance_gain") or d.get("importance") or 0.0)))
    elif isinstance(data, dict):
        items = [(str(k), float(v)) for k, v in data.items()]
    items.sort(key=lambda x: x[1], reverse=True)
    total = sum(v for _, v in items) or 1.0
    return [{"feature": f, "gain": v, "share": v / total} for f, v in items[:top]]


async def build_fraud_model_card(
    db,
    upload_id: str,
    *,
    tenant_name: str | None = None,
    version: str | None = None,
    block_threshold: float = 0.80,
) -> dict[str, Any]:
    import uuid as _uuid
    from sqlalchemy import select
    from app.model_paths import packaged_fraud_models_dir
    from app.services.feature_engine import FEATURE_NAMES
    from app.services.fraud_upload_eval import build_upload_feature_matrix
    from app.services.fraud_validation import holdout_validate
    from app.models.model_registry import ModelRegistry
    from app.models.training_data import TrainingUpload

    uid = _uuid.UUID(upload_id)

    # Live holdout performance (the honest numbers).
    perf: dict[str, Any] | None = None
    perf_error = None
    try:
        X, y, amounts, timestamps = await build_upload_feature_matrix(db, uid)
        r = holdout_validate(X, y, amounts, timestamps=timestamps, block_threshold=block_threshold)
        b = r["at_block"]
        _ho = r.get("holdout", {})
        _method = (
            "80/20 chronological out-of-time holdout on the training dataset"
            if _ho.get("split_method") == "chronological_out_of_time"
            else "80/20 stratified random holdout on the training dataset"
        )
        perf = {
            "method": _method,
            "split_method": _ho.get("split_method"),
            "validation_boundary": _ho.get("boundary"),
            "n_holdout": r.get("holdout", {}).get("n_holdout"),
            "n_train": r.get("holdout", {}).get("n_train"),
            "auc": r.get("auc"),
            "detection_rate": b["detection_rate"],
            "false_positive_rate": b["false_positive_rate"],
            "precision": b["precision"],
            "alert_rate": b["alert_rate"],
            "block_threshold": block_threshold,
            "prevalence": r.get("prevalence"),
        }
    except Exception as exc:  # noqa: BLE001
        perf_error = str(exc)

    # Lineage from the registry (tenant model preferred).
    up = (await db.execute(select(TrainingUpload).where(TrainingUpload.id == uid))).scalar_one_or_none()
    tenant_id = (up.tenant_id if up else None) or ((up.meta or {}).get("tenant_id") if up else None)
    lineage: dict[str, Any] = {}
    reg_version = version
    if tenant_id:
        regs = (await db.execute(
            select(ModelRegistry).where(
                ModelRegistry.tenant_id == _uuid.UUID(str(tenant_id)),
                ModelRegistry.model_type == "fraud",
            ).order_by(ModelRegistry.created_at.desc())
        )).scalars().all()
        # The model card describes the LIVE model — prefer the active one, not a shadow/challenger.
        reg = next((r for r in regs if str(r.status).lower() == "active"), None) or (regs[0] if regs else None)
        if reg:
            reg_version = reg_version or reg.version
            meta = reg.metadata_json if isinstance(reg.metadata_json, dict) else {}
            lineage = meta.get("lineage") if isinstance(meta.get("lineage"), dict) else {}

    top_features = _load_top_features(packaged_fraud_models_dir())

    # Champion vs challenger, from the last 7 days of live inference traces (if any).
    cc = None
    if tenant_id:
        from datetime import timedelta
        from app.models.model_registry import InferenceTrace

        cutoff = datetime.now(timezone.utc) - timedelta(hours=168)
        traces = (await db.execute(
            select(InferenceTrace).where(
                InferenceTrace.tenant_id == _uuid.UUID(str(tenant_id)),
                InferenceTrace.model_type == "fraud",
                InferenceTrace.created_at >= cutoff,
            ).order_by(InferenceTrace.created_at.desc()).limit(5000)
        )).scalars().all()
        pairs: list[tuple[str, str]] = []
        champ_ver = None
        chal_ver = None
        for t in traces:
            cdec = str(t.decision or "").upper()
            tv = t.trace_json if isinstance(t.trace_json, dict) else {}
            mv = tv.get("mapper_validation") if isinstance(tv.get("mapper_validation"), dict) else {}
            shadow = mv.get("shadow") if isinstance(mv.get("shadow"), dict) else {}
            sdec = str(shadow.get("candidate_decision") or "").upper()
            if cdec and sdec:
                pairs.append((cdec, sdec))
                champ_ver = champ_ver or t.model_version
                chal_ver = chal_ver or shadow.get("candidate_model_version")
        if pairs:
            def _rate(side: int, decision: str) -> float:
                return sum(1 for p in pairs if p[side] == decision) / len(pairs)
            cc = {
                "compared": len(pairs),
                "champion_version": champ_ver,
                "challenger_version": chal_ver,
                "champion": {"approve": _rate(0, "APPROVE"), "otp": _rate(0, "REQUEST_OTP"), "block": _rate(0, "BLOCK")},
                "challenger": {"approve": _rate(1, "APPROVE"), "otp": _rate(1, "REQUEST_OTP"), "block": _rate(1, "BLOCK")},
                "disagree_rate": sum(1 for c, s in pairs if c != s) / len(pairs),
            }

    return {
        "schema_version": "1.0",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "model": {
            "name": "Fraud Detection Model",
            "type": "Binary classification (fraud risk scoring)",
            "version": reg_version or "unversioned",
            "owner": tenant_name or "BankAI Platform (multi-tenant)",
            "framework": "LightGBM (gradient-boosted trees) with an ensemble",
            "purpose": ("Score each payment for fraud risk in real time so the bank can approve, "
                        "challenge with OTP, or block it, with a plain-English reason."),
        },
        "intended_use": [
            "Real-time risk scoring of card/transfer payments at authorization.",
            "Feeding a policy layer that maps the score to APPROVE / REQUEST_OTP / BLOCK.",
            "Assisting human fraud analysts (not replacing them) with explainable scores.",
        ],
        "out_of_scope_use": [
            "Automated account closure or law-enforcement referral without human review.",
            "Credit/lending decisions or any use beyond fraud risk.",
            "Sole basis for a permanent adverse action against a customer.",
        ],
        "architecture": {
            "components": [
                "LightGBM classifier — primary fraud pattern model",
                "Isolation Forest — anomaly / novelty detector",
                "Rules engine — explicit compliance/hard-limit rules",
                "Graph / GNN ring detection — network risk",
            ],
            "blending": "Component scores blended by tenant-configurable weights into one final risk score.",
            "calibration": "Isotonic + Platt calibration so a score of 0.80 reflects ~80% real fraud likelihood.",
            "explainability": "SHAP (TreeExplainer) produces per-decision reasons.",
        },
        "training_data": {
            "source": (up.filename if up else "uploaded labeled dataset"),
            "n_rows": (perf["n_train"] + perf["n_holdout"]) if perf else None,
            "prevalence": perf["prevalence"] if perf else None,
            "features_count": len(FEATURE_NAMES),
            "feature_groups": FEATURE_GROUPS,
            "label_definition": "1 = CONFIRMED_FRAUD; 0 = FALSE_POSITIVE or CONFIRMED_LEGIT.",
            "dataset_version": lineage.get("dataset_version"),
        },
        "performance": perf,
        "performance_error": perf_error,
        "champion_challenger": cc,
        "top_features": top_features,
        "fairness": {
            "status": "available",
            "note": ("A bias/fairness audit slices decisions and errors across customer segments "
                     "(country, channel, amount band, merchant) and flags disparate impact — "
                     "generated as a separate report ('Fairness audit')."),
        },
        "limitations": [
            "Performance reflects the dataset it was trained on; real-world results require a shadow pilot on the bank's data.",
            "Rare fraud patterns with few historical examples are harder to catch.",
            "The model scores risk only — the final decision depends on the tenant's policy thresholds.",
            "Synthetic or non-representative training data inflates metrics (e.g. 0% false positives).",
        ],
        "monitoring": {
            "drift": "Score-distribution drift compared to a KPI-snapshot baseline; alerts on shift.",
            "retrain_triggers": "Trust below threshold, high duplicate rate, or a scheduled monthly cadence.",
            "shadow_and_rollback": "New versions run in shadow, then canary, then active; instant rollback available.",
            "human_feedback": "Confirmed fraud/not-fraud outcomes are labeled and feed the next retrain.",
        },
        "governance": {
            "artifact_uri": lineage.get("artifact_uri"),
            "artifact_sha256": lineage.get("artifact_sha256"),
            "contract_version": lineage.get("contract_version"),
            "mapper_version": lineage.get("mapper_version"),
            "independent_validation": "pending",
            "model_risk_signoff": "pending",
            "approved_by": None,
            "approved_at": None,
        },
    }


# ── HTML render ──────────────────────────────────────────────────────────────

def _pct(x: Any) -> str:
    try:
        return f"{float(x) * 100:.1f}%"
    except (TypeError, ValueError):
        return "—"


def _val(x: Any) -> str:
    return "—" if x in (None, "") else html.escape(str(x))


def render_model_card_pdf(card: dict[str, Any], *, subtitle: str = "") -> bytes:
    """Render the model card as a PDF (reportlab) — a printable governance document."""
    from io import BytesIO
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    m = card["model"]
    perf = card.get("performance")
    td = card["training_data"]
    gov = card["governance"]
    cc = card.get("champion_challenger")

    styles = getSampleStyleSheet()
    h1 = ParagraphStyle("h1", parent=styles["Title"], fontSize=18, spaceAfter=2, alignment=0)
    h2 = ParagraphStyle("h2", parent=styles["Heading2"], fontSize=12, spaceBefore=13, spaceAfter=4,
                        textColor=colors.HexColor("#125e7a"))
    body = ParagraphStyle("body", parent=styles["Normal"], fontSize=9.5, leading=13)
    small = ParagraphStyle("small", parent=styles["Normal"], fontSize=8, textColor=colors.grey, leading=11)

    def kv(pairs):
        data = [[Paragraph(f"<b>{html.escape(str(k))}</b>", body), Paragraph(html.escape(str(v)), body)] for k, v in pairs]
        t = Table(data, colWidths=[46 * mm, None])
        t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), 3), ("TOPPADDING", (0, 0), (-1, -1), 3)]))
        return t

    story = [Paragraph(f"Model Card — {html.escape(m['name'])}", h1),
             Paragraph(html.escape(subtitle or f"Version {m['version']} · {m['owner']}"), small),
             Spacer(1, 4)]

    story += [Paragraph("Overview", h2), kv([
        ("Type", m["type"]), ("Version", m["version"]), ("Framework", m["framework"]),
        ("Owner", m["owner"]), ("Purpose", m["purpose"]),
    ])]

    story.append(Paragraph("Performance", h2))
    if perf:
        story.append(kv([
            ("AUC", round(perf["auc"], 3) if perf.get("auc") is not None else "—"),
            ("Detection rate", _pct(perf["detection_rate"])),
            ("False-positive rate", _pct(perf["false_positive_rate"])),
            ("Precision", _pct(perf["precision"])),
            ("Method", perf["method"]),
        ]))
    else:
        story.append(Paragraph("Not available for this card.", body))

    if cc:
        story.append(Paragraph("Champion vs challenger", h2))
        data = [
            ["Model", "Approve", "OTP", "Block"],
            [f"Champion {cc['champion_version'] or ''}", _pct(cc["champion"]["approve"]), _pct(cc["champion"]["otp"]), _pct(cc["champion"]["block"])],
            [f"Challenger {cc['challenger_version'] or ''}", _pct(cc["challenger"]["approve"]), _pct(cc["challenger"]["otp"]), _pct(cc["challenger"]["block"])],
        ]
        t = Table(data, colWidths=[72 * mm, None, None, None])
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef2f7")),
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#dce3ec")),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4), ("TOPPADDING", (0, 0), (-1, -1), 4),
        ]))
        story.append(t)
        story.append(Paragraph(
            f"{cc['compared']:,} payments scored by both models (last 7 days) · disagreement {_pct(cc['disagree_rate'])}.", small))

    story += [Paragraph("Training data", h2), kv([
        ("Source", td["source"]), ("Rows", td.get("n_rows") or "—"),
        ("Features", f"{td['features_count']} signals"), ("Label", td["label_definition"]),
        ("Dataset version", td.get("dataset_version") or "—"),
    ])]

    story.append(Paragraph("Limitations", h2))
    for lim in card["limitations"]:
        story.append(Paragraph(f"• {html.escape(str(lim))}", body))

    story += [Paragraph("Governance &amp; lineage", h2), kv([
        ("Artifact URI", gov.get("artifact_uri") or "—"),
        ("Contract / mapper", f"{gov.get('contract_version') or '—'} / {gov.get('mapper_version') or '—'}"),
        ("Independent validation", gov.get("independent_validation") or "pending"),
        ("Model-risk sign-off", gov.get("model_risk_signoff") or "pending"),
    ])]

    story += [Spacer(1, 10), Paragraph(
        "Generated by the BankAI model-card generator. Sections marked 'pending' require an "
        "outside party and are not asserted as complete. Not a compliance attestation.", small)]

    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm,
                            topMargin=18 * mm, bottomMargin=16 * mm, title=f"Model Card - {m['name']}")
    doc.build(story)
    return buf.getvalue()


def render_model_card_html(card: dict[str, Any], *, subtitle: str = "") -> str:
    m = card["model"]
    perf = card.get("performance")
    td = card["training_data"]
    gov = card["governance"]

    def li_list(items: list[str]) -> str:
        return "".join(f"<li>{html.escape(str(i))}</li>" for i in items)

    perf_block = '<p class="muted">Performance could not be computed for this card.</p>'
    if perf:
        perf_block = f"""<div class="tiles">
          <div class="tile"><div class="tl">AUC</div><div class="tv">{_val(round(perf['auc'],3) if perf.get('auc') is not None else None)}</div></div>
          <div class="tile"><div class="tl">Detection rate</div><div class="tv good">{_pct(perf['detection_rate'])}</div></div>
          <div class="tile"><div class="tl">False-positive rate</div><div class="tv warn">{_pct(perf['false_positive_rate'])}</div></div>
          <div class="tile"><div class="tl">Precision</div><div class="tv">{_pct(perf['precision'])}</div></div>
        </div>
        <p class="muted">{html.escape(perf['method'])} · block threshold {perf['block_threshold']:.2f} · {_val(perf.get('n_holdout'))} held-out payments.</p>"""

    groups = "".join(
        f'<tr><td>{html.escape(g)}</td><td class="mono">{n}</td></tr>' for g, n in td["feature_groups"].items()
    )
    top_feats = "".join(
        f'<tr><td class="mono">{html.escape(f["feature"])}</td><td>{_pct(f["share"])}</td></tr>'
        for f in (card.get("top_features") or [])
    ) or '<tr><td colspan="2">Feature importances not available.</td></tr>'

    cc = card.get("champion_challenger")
    cc_block = ""
    if cc:
        def _rowcc(kind_label: str, ver: str, r: dict, tone: str) -> str:
            return (f'<tr><td class="mono {tone}">{html.escape(kind_label)} '
                    f'<span class="muted">{html.escape(str(ver or "—"))}</span></td>'
                    f'<td>{_pct(r["approve"])}</td><td>{_pct(r["otp"])}</td><td>{_pct(r["block"])}</td></tr>')
        cc_block = f"""<div class="tablewrap"><table>
          <thead><tr><th>Model</th><th>Approve</th><th>OTP</th><th>Block</th></tr></thead>
          <tbody>{_rowcc("Champion", cc["champion_version"], cc["champion"], "")}{_rowcc("Challenger", cc["challenger_version"], cc["challenger"], "")}</tbody>
        </table></div>
        <p class="muted">{cc["compared"]:,} payments scored by both models (last 7 days) · disagreement {_pct(cc["disagree_rate"])}.</p>"""

    arch = card["architecture"]
    comps = "".join(f"<li>{html.escape(c)}</li>" for c in arch["components"])
    gen = card["generated_at"][:19].replace("T", " ") + " UTC"
    sub = html.escape(subtitle) if subtitle else f'Version {_val(m["version"])} · {_val(m["owner"])}'

    def section(title: str, body: str) -> str:
        return f'<section><h2>{html.escape(title)}</h2>{body}</section>'

    return _card_html_document(card, m, sub, gen, comps, arch, td, groups, top_feats,
                               perf_block, cc_block)


def _card_html_document(card, m, sub, gen, comps, arch, td, groups, top_feats, perf_block, cc_block) -> str:
    def section(title: str, body: str) -> str:
        return f'<section><h2>{html.escape(title)}</h2>{body}</section>'

    def li_list(items: list[Any]) -> str:
        return "".join(f"<li>{html.escape(str(i))}</li>" for i in items)

    gov = card["governance"]
    return f"""<!doctype html><html><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>Model Card — {html.escape(m['name'])}</title>
<style>
:root{{--bg:#f5f7fa;--surface:#fff;--surface2:#eef2f7;--ink:#152234;--soft:#4a5b70;--faint:#7e8ea3;--line:#dce3ec;--accent:#125e7a;--accentbg:#d9eaf0;--good:#146c43;--warn:#9a4a12;--mono:ui-monospace,Menlo,Consolas,monospace;--sans:ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}}
@media(prefers-color-scheme:dark){{:root{{--bg:#0b1017;--surface:#111926;--surface2:#16202e;--ink:#dce5f0;--soft:#9db0c6;--faint:#69798f;--line:#222e3d;--accent:#3fb6d6;--accentbg:#0f2c37;--good:#5ccf90;--warn:#e0a662}}}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--ink);font-family:var(--sans);line-height:1.6;-webkit-font-smoothing:antialiased}}
.wrap{{max-width:820px;margin:0 auto;padding:34px clamp(16px,4vw,40px) 70px}}
.eyebrow{{font-family:var(--mono);font-size:12px;letter-spacing:.15em;text-transform:uppercase;color:var(--accent);margin:0 0 8px}}
h1{{font-size:clamp(25px,4vw,34px);margin:0 0 6px;letter-spacing:-.02em}}
.meta{{color:var(--faint);font-size:13px;font-family:var(--mono);margin:0 0 8px}}
section{{padding:22px 0;border-top:1px solid var(--line)}}
h2{{font-size:18px;margin:0 0 12px;letter-spacing:-.01em}}
p{{margin:0 0 10px;max-width:70ch}} .muted{{color:var(--faint);font-size:13px}}
ul{{margin:6px 0;padding-left:20px}} li{{margin:5px 0;max-width:70ch}}
.kv{{display:grid;grid-template-columns:200px 1fr;gap:6px 16px;font-size:14px}} .kv dt{{color:var(--faint);font-family:var(--mono);font-size:12.5px}} .kv dd{{margin:0}}
.tiles{{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:12px;margin:6px 0 8px}}
.tile{{background:var(--surface);border:1px solid var(--line);border-radius:11px;padding:13px 15px}}
.tl{{font-family:var(--mono);font-size:10.5px;letter-spacing:.05em;text-transform:uppercase;color:var(--faint)}} .tv{{font-size:23px;font-weight:700;margin-top:4px;font-variant-numeric:tabular-nums}} .tv.good{{color:var(--good)}} .tv.warn{{color:var(--warn)}}
.tablewrap{{overflow-x:auto;border:1px solid var(--line);border-radius:11px;margin:6px 0}}
table{{border-collapse:collapse;width:100%;font-size:13.5px;background:var(--surface);min-width:320px}}
th{{text-align:left;font-family:var(--mono);font-size:11px;text-transform:uppercase;color:var(--faint);padding:9px 13px;border-bottom:1px solid var(--line);background:var(--surface2)}}
td{{padding:9px 13px;border-bottom:1px solid var(--line)}} tr:last-child td{{border-bottom:none}} .mono{{font-family:var(--mono)}}
.pending{{display:inline-block;font-family:var(--mono);font-size:11px;color:var(--warn);background:#f6e7d6;padding:2px 8px;border-radius:6px}}
@media(prefers-color-scheme:dark){{.pending{{background:#2a1e10}}}}
footer{{margin-top:34px;padding-top:16px;border-top:1px solid var(--line);color:var(--faint);font-size:12px}}
</style></head><body><div class="wrap">
<p class="eyebrow">Model card · governance document</p>
<h1>{html.escape(m['name'])}</h1>
<p class="meta">{sub} · generated {gen}</p>

{section("Overview", f'''<dl class="kv">
  <dt>Type</dt><dd>{_val(m["type"])}</dd>
  <dt>Version</dt><dd class="mono">{_val(m["version"])}</dd>
  <dt>Framework</dt><dd>{_val(m["framework"])}</dd>
  <dt>Owner</dt><dd>{_val(m["owner"])}</dd>
  <dt>Purpose</dt><dd>{_val(m["purpose"])}</dd>
</dl>''')}

{section("Intended use", f'<ul>{li_list(card["intended_use"])}</ul>')}
{section("Out-of-scope use", f'<ul>{li_list(card["out_of_scope_use"])}</ul>')}

{section("Architecture", f'''<ul>{comps}</ul>
  <p><b>Blending:</b> {html.escape(arch["blending"])}</p>
  <p><b>Calibration:</b> {html.escape(arch["calibration"])}</p>
  <p><b>Explainability:</b> {html.escape(arch["explainability"])}</p>''')}

{section("Training data", f'''<dl class="kv">
  <dt>Source</dt><dd>{_val(td["source"])}</dd>
  <dt>Rows</dt><dd>{_val(td["n_rows"])}</dd>
  <dt>Fraud prevalence</dt><dd>{_pct(td["prevalence"]) if td.get("prevalence") is not None else "—"}</dd>
  <dt>Features</dt><dd>{_val(td["features_count"])} signals</dd>
  <dt>Label</dt><dd>{_val(td["label_definition"])}</dd>
  <dt>Dataset version</dt><dd class="mono">{_val(td["dataset_version"])}</dd>
</dl>
<div class="tablewrap"><table><thead><tr><th>Feature group</th><th>Signals</th></tr></thead><tbody>{groups}</tbody></table></div>''')}

{section("Performance", perf_block)}

{section("Champion vs challenger", cc_block) if cc_block else ""}

{section("Top features by importance", f'<div class="tablewrap"><table><thead><tr><th>Feature</th><th>Share of importance</th></tr></thead><tbody>{top_feats}</tbody></table></div>')}

{section("Fairness", f'<p>{html.escape(card["fairness"]["note"])} <span class="pending">status: {html.escape(card["fairness"]["status"])}</span></p>')}
{section("Limitations", f'<ul>{li_list(card["limitations"])}</ul>')}

{section("Monitoring & maintenance", f'''<dl class="kv">
  <dt>Drift</dt><dd>{html.escape(card["monitoring"]["drift"])}</dd>
  <dt>Retrain triggers</dt><dd>{html.escape(card["monitoring"]["retrain_triggers"])}</dd>
  <dt>Deployment</dt><dd>{html.escape(card["monitoring"]["shadow_and_rollback"])}</dd>
  <dt>Feedback loop</dt><dd>{html.escape(card["monitoring"]["human_feedback"])}</dd>
</dl>''')}

{section("Governance & lineage", f'''<dl class="kv">
  <dt>Artifact URI</dt><dd class="mono">{_val(gov["artifact_uri"])}</dd>
  <dt>Artifact SHA-256</dt><dd class="mono">{_val((gov.get("artifact_sha256") or "")[:24] + "…" if gov.get("artifact_sha256") else None)}</dd>
  <dt>Contract / mapper</dt><dd class="mono">{_val(gov.get("contract_version"))} / {_val(gov.get("mapper_version"))}</dd>
  <dt>Independent validation</dt><dd><span class="pending">{_val(gov["independent_validation"])}</span></dd>
  <dt>Model-risk sign-off</dt><dd><span class="pending">{_val(gov["model_risk_signoff"])}</span></dd>
</dl>''')}

<footer>Generated by the BankAI model-card generator. Sections marked "pending" require an independent party or sign-off and are not asserted as complete. This document reflects the model and dataset at generation time; it is not a compliance attestation.</footer>
</div></body></html>"""
