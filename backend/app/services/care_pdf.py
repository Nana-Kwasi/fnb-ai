from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from io import BytesIO
from typing import Any

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class StatementRow:
    timestamp: datetime | None
    transaction_id: str
    amount: float
    currency: str
    merchant: str | None
    merchant_category: str | None
    decision: str | None


def _fmt_dt(dt: datetime | None, tz: ZoneInfo, tz_label: str) -> str:
    if not dt:
        return "—"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local = dt.astimezone(tz)
    return local.strftime("%d %b %Y, %H:%M ") + tz_label


# ── Rendered-statement cache ──────────────────────────────────────────────────────────────
# The chat turn now renders the statement while it reports progress to the customer, so the
# bytes exist before the download link is tapped. Without somewhere to put them the document
# would be built twice — once to be able to say truthfully that it was built, and again when the
# link is opened — which is both wasteful and slower for the customer at the moment they are
# waiting.
#
# Deliberately a small in-process dict, not a cache service: the entries live as long as the
# download token itself (5 minutes), a statement is a handful of hundred kilobytes, and a miss is
# free — the route re-renders exactly as it always did. Under multiple workers the download may
# land on a process that did not build it, which is a miss, not a bug.
_STATEMENT_CACHE: dict[str, tuple[float, bytes]] = {}
_STATEMENT_CACHE_TTL_SECONDS = 300
_STATEMENT_CACHE_MAX = 4


#: What a statement is allowed to contain. "all" is every transaction; the rest narrow by what
#: the fraud model decided, because that is the distinction customers actually ask for —
#: "just the ones you stopped", "only the ones that needed a code".
STATEMENT_CONTENTS = ("all", "fraud", "otp", "normal")


def statement_cache_key(
    tenant_id: str, customer_external_id: str, range_key: str, content: str = "all"
) -> str:
    """Identity of a statement: who it is for, what period, and what it includes.

    ``content`` is part of the identity. Without it a filtered statement and a full one for the
    same period share a cache entry, and whichever was built first is served to both.
    """
    return f"{tenant_id}|{customer_external_id}|{range_key}|{content or 'all'}"


def statement_rows_for_content(rows: list, content: str) -> list:
    """Narrow rows to what the customer asked for. Unknown content means everything."""
    c = (content or "all").lower()
    if c == "all":
        return rows

    def decision_of(r) -> str:
        return str(getattr(r, "decision", None) or "").upper()

    if c == "fraud":
        # Anything the model did not wave through.
        return [r for r in rows if decision_of(r) not in ("", "APPROVE")]
    if c == "otp":
        return [r for r in rows if decision_of(r) == "REQUEST_OTP"]
    if c == "normal":
        return [r for r in rows if decision_of(r) in ("", "APPROVE")]
    return rows


def cache_statement(key: str, pdf_bytes: bytes) -> None:
    now = time.monotonic()
    # Drop expired entries first so the size cap doesn't evict a live statement to make room.
    for k, (stamp, _) in list(_STATEMENT_CACHE.items()):
        if now - stamp > _STATEMENT_CACHE_TTL_SECONDS:
            _STATEMENT_CACHE.pop(k, None)
    while len(_STATEMENT_CACHE) >= _STATEMENT_CACHE_MAX:
        oldest = min(_STATEMENT_CACHE, key=lambda k: _STATEMENT_CACHE[k][0])
        _STATEMENT_CACHE.pop(oldest, None)
    _STATEMENT_CACHE[key] = (now, pdf_bytes)


def cached_statement(key: str) -> bytes | None:
    entry = _STATEMENT_CACHE.get(key)
    if entry is None:
        return None
    stamp, payload = entry
    if time.monotonic() - stamp > _STATEMENT_CACHE_TTL_SECONDS:
        _STATEMENT_CACHE.pop(key, None)
        return None
    return payload


def render_statement_pdf(
    *,
    bank_name: str,
    customer_external_id: str,
    range_label: str,
    tz_name: str,
    rows: list[StatementRow],
    stats: dict[str, Any] | None = None,
) -> bytes:
    tz = ZoneInfo(tz_name)
    tz_label = "GMT" if tz_name == "Africa/Accra" else (datetime.now(tz).strftime("%Z") or tz_name)
    buf = BytesIO()

    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
        title="Transaction Statement",
        author=bank_name or "BankAI",
    )

    styles = getSampleStyleSheet()
    story = []

    story.append(Paragraph(f"<b>{bank_name or 'BankAI'}</b>", styles["Title"]))
    story.append(Paragraph("Account Transaction Statement", styles["Heading2"]))
    story.append(Spacer(1, 6))
    story.append(Paragraph(f"<b>Customer ID:</b> {customer_external_id}", styles["Normal"]))
    story.append(Paragraph(f"<b>Statement period:</b> {range_label}", styles["Normal"]))
    story.append(Paragraph(f"<b>Timezone:</b> {tz_label} ({tz_name})", styles["Normal"]))
    story.append(Spacer(1, 10))

    if stats:
        by = stats.get("by_decision") or {}
        parts = []
        for k in ("APPROVE", "LIMITED_APPROVAL", "REQUEST_OTP", "BLOCK"):
            if k in by:
                parts.append(f"{k}: {by.get(k)}")
        breakdown = ", ".join(parts) if parts else "—"
        story.append(Paragraph(f"<b>Total:</b> {stats.get('total_transactions', 0)}", styles["Normal"]))
        story.append(Paragraph(f"<b>Scored:</b> {stats.get('scored_transactions', 0)}", styles["Normal"]))
        story.append(Paragraph(f"<b>Fraud-like:</b> {stats.get('fraud_like_transactions', 0)} (BLOCK + REQUEST_OTP)", styles["Normal"]))
        story.append(Paragraph(f"<b>Decision breakdown:</b> {breakdown}", styles["Normal"]))
        story.append(Spacer(1, 10))

    data = [
        ["Date", "Transaction ID", "Amount", "Merchant/Type", "Decision"],
    ]
    for r in rows:
        merchant = r.merchant or r.merchant_category or "—"
        amt = f"{r.amount:,.2f} {r.currency}"
        data.append(
            [
                _fmt_dt(r.timestamp, tz, tz_label),
                r.transaction_id,
                amt,
                merchant,
                r.decision or "—",
            ]
        )

    table = Table(data, colWidths=[32 * mm, 40 * mm, 28 * mm, 52 * mm, 25 * mm])
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, 0), 9),
                ("ALIGN", (2, 1), (2, -1), "RIGHT"),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#334155")),
                ("FONTSIZE", (0, 1), (-1, -1), 8),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]
        )
    )
    story.append(table)
    story.append(Spacer(1, 10))
    story.append(Paragraph(f"Generated by {bank_name or 'BankAI'} Care.", styles["Normal"]))

    doc.build(story)
    return buf.getvalue()

