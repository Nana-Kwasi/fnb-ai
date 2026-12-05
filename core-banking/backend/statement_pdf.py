"""
First National Bank Ghana account statements as PDF.

Laid out the way a bank statement is read: who and which account at the top, the four numbers
that matter (opening, money in, money out, closing) in one strip, then every transaction with a
running balance. Every page carries the bank's header, the regulator line and "Page x of y", and
the last page carries a verification code and QR — anyone handed the paper can check with the
bank that it is genuine and unedited.
"""
from __future__ import annotations

import io
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from reportlab.graphics import renderPDF
from reportlab.graphics.barcode import qr as rqr
from reportlab.graphics.shapes import Drawing
from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas as pdfcanvas
from reportlab.platypus import (
    KeepTogether,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

TEAL = colors.HexColor("#00A9AC")
TEAL_DEEP = colors.HexColor("#007D77")
ORANGE = colors.HexColor("#FA9D1E")
INK = colors.HexColor("#14262A")
MUTED = colors.HexColor("#5E7270")
LINE = colors.HexColor("#D8E6E5")
ZEBRA = colors.HexColor("#F4FAFA")
TINT = colors.HexColor("#EAF7F6")

LOGO = Path(__file__).parent / "assets" / "fnb-roundel.png"
BANK = "First National Bank Ghana Limited"
BANK_LINES = [
    "Head Office, Accra, Ghana",
    "Customer care 0800 770 522",
]
REGULATOR = "Licensed and regulated by the Bank of Ghana. A member of the FirstRand Group."

W, H = A4
LM = RM = 16 * mm


@dataclass
class Row:
    at: datetime | None
    description: str
    reference: str
    amount: float
    balance: float


def _money(v: float, ccy: str = "") -> str:
    s = f"{abs(v):,.2f}"
    return f"-{s}" if v < 0 else s


class _NumberedCanvas(pdfcanvas.Canvas):
    """Two-pass canvas so every page can say "Page x of y"."""

    def __init__(self, *a, footer_cb=None, **kw):
        super().__init__(*a, **kw)
        self._saved = []
        self._footer_cb = footer_cb

    def showPage(self):
        self._saved.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._saved)
        for state in self._saved:
            self.__dict__.update(state)
            if self._footer_cb:
                self._footer_cb(self, self._pageNumber, total)
            super().showPage()
        super().save()


def build_statement(
    *,
    holder: str,
    address: str | None,
    account_name: str,
    account_number: str,
    currency: str,
    period_from: date,
    period_to: date,
    opening: float,
    closing: float,
    rows: list[Row],
    verification_code: str,
    official: bool = False,
    issued: datetime | None = None,
) -> bytes:
    issued = issued or datetime.now()
    money_in = sum(r.amount for r in rows if r.amount > 0)
    money_out = -sum(r.amount for r in rows if r.amount < 0)
    title = "Official Account Statement" if official else "Account Statement"
    period = f"{period_from:%d %b %Y} – {period_to:%d %b %Y}"

    def header(c: pdfcanvas.Canvas, first: bool) -> None:
        c.saveState()
        c.setFillColor(TEAL)
        c.rect(0, H - 4 * mm, W, 4 * mm, stroke=0, fill=1)
        c.setFillColor(ORANGE)
        c.rect(0, H - 5.2 * mm, W * 0.22, 1.2 * mm, stroke=0, fill=1)
        top = H - 13 * mm
        if LOGO.exists():
            c.drawImage(str(LOGO), LM - 2 * mm, top - 13 * mm, 17 * mm, 17 * mm, mask="auto", preserveAspectRatio=True)
        c.setFillColor(TEAL_DEEP)
        c.setFont("Helvetica-Bold", 15)
        c.drawString(LM + 17 * mm, top - 4 * mm, "First National Bank")
        c.setFillColor(MUTED)
        c.setFont("Helvetica", 8)
        c.drawString(LM + 17 * mm, top - 9 * mm, BANK)
        c.drawString(LM + 17 * mm, top - 12.8 * mm, "  ·  ".join(BANK_LINES))
        c.setFillColor(INK)
        c.setFont("Helvetica-Bold", 13 if first else 11)
        c.drawRightString(W - RM, top - 4 * mm, title)
        c.setFont("Helvetica", 8.5)
        c.setFillColor(MUTED)
        c.drawRightString(W - RM, top - 9 * mm, f"Statement period  {period}")
        c.drawRightString(W - RM, top - 12.8 * mm, f"Account  {account_number}  ·  {currency}")
        c.setStrokeColor(LINE)
        c.setLineWidth(0.6)
        c.line(LM, top - 17 * mm, W - RM, top - 17 * mm)
        c.restoreState()

    def footer(c: pdfcanvas.Canvas, page: int, total: int) -> None:
        c.saveState()
        c.setStrokeColor(LINE)
        c.setLineWidth(0.6)
        c.line(LM, 17 * mm, W - RM, 17 * mm)
        c.setFont("Helvetica", 7)
        c.setFillColor(MUTED)
        c.drawString(LM, 12.5 * mm, f"{BANK}. {REGULATOR}")
        c.drawString(LM, 9 * mm, f"Verification code {verification_code}  ·  Verify in the FNB app or call 0800 770 522")
        c.drawRightString(W - RM, 12.5 * mm, f"Page {page} of {total}")
        c.drawRightString(W - RM, 9 * mm, f"Issued {issued:%d %b %Y %H:%M}")
        c.restoreState()

    st_label = ParagraphStyle("label", fontName="Helvetica", fontSize=7.5, textColor=MUTED, leading=10)
    st_value = ParagraphStyle("value", fontName="Helvetica-Bold", fontSize=10.5, textColor=INK, leading=13)
    st_holder = ParagraphStyle("holder", fontName="Helvetica-Bold", fontSize=11.5, textColor=INK, leading=14)
    st_small = ParagraphStyle("small", fontName="Helvetica", fontSize=8.5, textColor=MUTED, leading=11)
    st_cell = ParagraphStyle("cell", fontName="Helvetica", fontSize=8.3, textColor=INK, leading=10.5)
    st_num = ParagraphStyle("num", parent=st_cell, alignment=TA_RIGHT)
    st_numb = ParagraphStyle("numb", parent=st_num, fontName="Helvetica-Bold")
    st_ref = ParagraphStyle("ref", parent=st_cell, fontSize=7.3, textColor=MUTED)
    st_h = ParagraphStyle("h", fontName="Helvetica-Bold", fontSize=8, textColor=colors.white, leading=10)
    st_hr = ParagraphStyle("hr", parent=st_h, alignment=TA_RIGHT)

    story: list = []
    # Customer and account
    left = [Paragraph(holder.upper(), st_holder)]
    if address:
        left.append(Paragraph(address, st_small))
    left.append(Spacer(0, 2 * mm))
    left.append(Paragraph(f"Statement date: {issued:%d %B %Y}", st_small))
    acct = Table(
        [[Paragraph("Account", st_label), Paragraph(account_name, st_value)],
         [Paragraph("Account number", st_label), Paragraph(account_number, st_value)],
         [Paragraph("Currency", st_label), Paragraph(currency, st_value)],
         [Paragraph("Period", st_label), Paragraph(period, st_value)]],
        colWidths=[26 * mm, 56 * mm],
    )
    acct.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), TINT),
        ("ROUNDEDCORNERS", [6, 6, 6, 6]),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    top = Table([[left, acct]], colWidths=[W - LM - RM - 84 * mm, 84 * mm])
    top.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                             ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    story += [top, Spacer(0, 6 * mm)]

    # Summary strip
    def cell(label: str, value: str, accent=None):
        hexcol = "#" + (accent or INK).hexval()[2:]
        return [Paragraph(label, st_label), Paragraph(f'<font color="{hexcol}">{value}</font>', st_value)]
    summary = Table(
        [[cell("Opening balance", f"{currency} {_money(opening)}"),
          cell("Money in", f"{currency} {_money(money_in)}", TEAL_DEEP),
          cell("Money out", f"{currency} {_money(money_out)}", colors.HexColor("#B3392E")),
          cell("Closing balance", f"{currency} {_money(closing)}")]],
        colWidths=[(W - LM - RM) / 4] * 4,
    )
    summary.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.6, LINE),
        ("LINEBEFORE", (1, 0), (-1, -1), 0.6, LINE),
        ("BACKGROUND", (-1, 0), (-1, -1), TINT),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
    ]))
    story += [summary, Spacer(0, 7 * mm)]

    # Transactions
    head = [Paragraph("Date", st_h), Paragraph("Description", st_h), Paragraph("Reference", st_h),
            Paragraph("Money out", st_hr), Paragraph("Money in", st_hr), Paragraph("Balance", st_hr)]
    data = [head, [Paragraph(f"{period_from:%d %b %Y}", st_cell), Paragraph("<b>Opening balance</b>", st_cell), "",
                   "", "", Paragraph(_money(opening), st_numb)]]
    for r in rows:
        data.append([
            Paragraph(r.at.strftime("%d %b %Y") if r.at else "", st_cell),
            Paragraph((r.description or "").replace("&", "&amp;").replace("<", "&lt;")[:90], st_cell),
            Paragraph(r.reference[-14:], st_ref),
            Paragraph(_money(-r.amount) if r.amount < 0 else "", st_num),
            Paragraph(_money(r.amount) if r.amount > 0 else "", st_num),
            Paragraph(_money(r.balance), st_num),
        ])
    data.append([Paragraph(f"{period_to:%d %b %Y}", st_cell), Paragraph("<b>Closing balance</b>", st_cell), "",
                 Paragraph(f"<b>{_money(money_out)}</b>", st_num), Paragraph(f"<b>{_money(money_in)}</b>", st_num),
                 Paragraph(_money(closing), st_numb)])
    cw = [21 * mm, 67 * mm, 26 * mm, 22 * mm, 22 * mm, (W - LM - RM) - 158 * mm]
    tx = Table(data, colWidths=cw, repeatRows=1)
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), TEAL_DEEP),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 5), ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("LINEBELOW", (0, 1), (-1, -2), 0.3, LINE),
        ("BACKGROUND", (0, 1), (-1, 1), TINT),
        ("BACKGROUND", (0, -1), (-1, -1), TINT),
        ("LINEABOVE", (0, -1), (-1, -1), 0.8, TEAL_DEEP),
    ]
    for i in range(2, len(data) - 1):
        if i % 2 == 0:
            style.append(("BACKGROUND", (0, i), (-1, i), ZEBRA))
    tx.setStyle(TableStyle(style))
    story.append(tx)
    if not rows:
        story += [Spacer(0, 3 * mm), Paragraph("No transactions in this period.", st_small)]

    # Verification block (and stamp when official)
    q = rqr.QrCodeWidget(f"FNB-VERIFY:{verification_code}")
    b = q.getBounds()
    size = 24 * mm
    d = Drawing(size, size, transform=[size / (b[2] - b[0]), 0, 0, size / (b[3] - b[1]), 0, 0])
    d.add(q)
    verify_text = [
        Paragraph("<b>Is this statement genuine?</b>", ParagraphStyle("vt", parent=st_cell, fontSize=9.5)),
        Spacer(0, 1.5 * mm),
        Paragraph(f"Verification code <b>{verification_code}</b>", st_cell),
        Paragraph("Scan the code with the First National Bank app, or open Services › Verify a document, or call "
                  "0800 770 522. Do not accept a statement that does not verify — and check the figures match.", st_small),
    ]
    blk = Table([[d, verify_text]], colWidths=[30 * mm, W - LM - RM - 30 * mm])
    blk.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("BOX", (0, 0), (-1, -1), 0.6, LINE),
                             ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    end_note = Paragraph(
        "This statement was produced electronically by First National Bank Ghana Limited and is valid without a "
        "signature. Please check your entries and tell us within 30 days of anything you do not recognise. "
        "Deposits are protected under the Ghana Deposit Protection Scheme within its limits.", st_small)
    story += [Spacer(0, 6 * mm), KeepTogether([blk, Spacer(0, 3 * mm), end_note,
                                               Spacer(0, 2 * mm),
                                               Paragraph("— End of statement —", ParagraphStyle("end", parent=st_small, alignment=1))])]

    buf = io.BytesIO()
    first = {"done": False}

    def on_page(c, _doc):
        header(c, not first["done"])
        first["done"] = True
        if official:
            c.saveState()
            c.setStrokeColor(TEAL_DEEP)
            c.setFillColor(TEAL_DEEP)
            c.setLineWidth(1.6)
            sx, sy = W - RM - 22 * mm, 34 * mm
            c.setFillAlpha(0.9)
            c.circle(sx, sy, 15 * mm)
            c.circle(sx, sy, 12.5 * mm)
            c.setFont("Helvetica-Bold", 6.3)
            c.drawCentredString(sx, sy + 4 * mm, "FIRST NATIONAL BANK")
            c.drawCentredString(sx, sy + 1.2 * mm, "GHANA LIMITED")
            c.setFont("Helvetica-Bold", 7.5)
            c.drawCentredString(sx, sy - 2.8 * mm, f"{issued:%d %b %Y}".upper())
            c.setFont("Helvetica", 5.5)
            c.drawCentredString(sx, sy - 6 * mm, "OFFICIAL")
            c.restoreState()

    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=LM, rightMargin=RM, topMargin=38 * mm, bottomMargin=24 * mm,
                            title=f"{title} {account_number}", author=BANK, subject=period, creator=BANK)
    doc.build(story, onFirstPage=on_page, onLaterPages=on_page,
              canvasmaker=lambda *a, **k: _NumberedCanvas(*a, footer_cb=footer, **k))
    return buf.getvalue()
