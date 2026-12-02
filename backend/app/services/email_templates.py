"""The HTML the bank's staff actually receive.

Email is not the web. Every rule below is a workaround for something a mail client does:

  * **Tables, not flexbox or grid.** Outlook renders through Word's engine; modern layout simply
    does not exist there. Nested tables with fixed widths are what survives.
  * **Inline styles only.** Gmail strips <style> blocks in some views and most clients strip
    them in the forwarded copy, so a stylesheet means the design vanishes the moment somebody
    forwards it to a colleague — which for a booking is the most likely next action.
  * **A plain-text alternative, always.** Some clients and most notification previews show it,
    and a message that reads as a wall of markup on a lock screen is worse than plain text.
  * **The logo is a URL, not an attachment or a data URI.** Data URIs are blocked outright by
    Outlook and by Gmail on the web; a hosted image degrades to alt text instead of nothing.

Everything is built to survive images being switched off, which is the default in most
corporate mail. With no images the header still reads as the bank, and every fact in the
message is text.
"""
from __future__ import annotations

from html import escape

# FNB's palette, and the platform default for a bank that has not supplied one. Named here
# rather than imported so the email cannot break when the console or app is re-themed — an
# email is archived for years and must keep rendering as it did the day it was sent.
BRAND_TEAL = "#00857F"
BRAND_TEAL_DEEP = "#00615C"
BRAND_ACCENT = "#F58220"
INK = "#0F2B2A"
INK_SOFT = "#4A6B69"
RULE = "#DCE7E5"
CANVAS = "#EEF4F3"


def _initials(name: str) -> str:
    parts = [p for p in str(name or "").split() if p]
    return "".join(p[0] for p in parts[:2]).upper() or "B"


def _logo_block(bank_name: str, logo_url: str | None) -> str:
    """The masthead: the bank's logo if it has one, a wordmark if not.

    The fallback is not an apology. Most banks on the platform have not uploaded a logo, so the
    lettermark is what will actually render — it gets the same care as the image path, and the
    alt text on the image path is the bank's name so a blocked image degrades to the same
    words rather than to a broken-image icon.
    """
    safe_name = escape(bank_name)
    if logo_url:
        return (
            f'<img src="{escape(logo_url)}" alt="{safe_name}" width="230" '
            f'style="width:230px;max-width:70%;height:auto;border:0;display:block;" />'
        )
    return (
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>'
        f'<td style="width:38px;height:38px;background:{BRAND_TEAL};border-radius:9px;'
        f'text-align:center;vertical-align:middle;font-family:Helvetica,Arial,sans-serif;'
        f'font-size:15px;font-weight:700;color:#ffffff;letter-spacing:0.5px;">'
        f"{escape(_initials(bank_name))}</td>"
        f'<td style="padding-left:11px;font-family:Helvetica,Arial,sans-serif;font-size:15px;'
        f'font-weight:700;color:{INK};letter-spacing:-0.2px;">{safe_name}</td>'
        "</tr></table>"
    )


def _row(label: str, value: str, *, strong: bool = False) -> str:
    weight = "600" if strong else "400"
    return (
        "<tr>"
        f'<td style="padding:9px 0;border-bottom:1px solid {RULE};font-family:Helvetica,Arial,'
        f'sans-serif;font-size:12px;letter-spacing:0.4px;text-transform:uppercase;'
        f'color:{INK_SOFT};white-space:nowrap;vertical-align:top;width:130px;">{escape(label)}</td>'
        f'<td style="padding:9px 0;border-bottom:1px solid {RULE};font-family:Helvetica,Arial,'
        f'sans-serif;font-size:15px;color:{INK};font-weight:{weight};">{escape(value)}</td>'
        "</tr>"
    )


def booking_email_html(
    *,
    bank_name: str,
    logo_url: str | None,
    specialist_name: str,
    product_label: str,
    reference: str,
    customer_name: str,
    customer_account: str,
    customer_email: str | None,
    customer_phone: str | None,
    preferred_when: str,
    meeting_mode: str,
    office_location: str | None,
    customer_note: str | None,
) -> str:
    first = (specialist_name or "there").split(" ")[0]
    mode_label = "Online" if meeting_mode == "online" else "In person"

    rows = [
        _row("Customer", customer_name, strong=True),
        _row("Account", customer_account),
    ]
    if customer_email:
        rows.append(_row("Email", customer_email))
    if customer_phone:
        rows.append(_row("Phone", customer_phone))
    if not customer_email and not customer_phone:
        # Say it, rather than leaving two rows quietly absent. An adviser scanning this reads
        # the rows that are there and does not notice the ones that are not, so a booking with
        # no way to reach anybody looks exactly like a normal one until they try to act on it.
        rows.append(_row("Contact", "Not on file — reach them in the app", strong=True))
    rows.append(_row("Prefers", preferred_when, strong=True))
    rows.append(_row("Meeting", mode_label))
    if meeting_mode != "online" and office_location:
        rows.append(_row("Location", office_location))

    note_block = ""
    if customer_note:
        note_block = (
            f'<tr><td style="padding:18px 0 0;">'
            f'<div style="background:{CANVAS};border-left:3px solid {BRAND_TEAL};'
            f'border-radius:0 8px 8px 0;padding:13px 16px;font-family:Helvetica,Arial,sans-serif;'
            f'font-size:14px;line-height:1.55;color:{INK_SOFT};">'
            f'<span style="display:block;font-size:11px;letter-spacing:0.6px;'
            f'text-transform:uppercase;color:{BRAND_TEAL_DEEP};font-weight:700;'
            f'margin-bottom:4px;">What they asked</span>'
            f"{escape(customer_note)}</div></td></tr>"
        )

    mailto = ""
    if customer_email:
        subject = escape(f"Your {product_label.lower()} enquiry — {reference}")
        mailto = (
            f'<tr><td style="padding:24px 0 0;">'
            f'<a href="mailto:{escape(customer_email)}?subject={subject}" '
            f'style="display:inline-block;background:{BRAND_TEAL};color:#ffffff;'
            f'font-family:Helvetica,Arial,sans-serif;font-size:15px;font-weight:600;'
            f'text-decoration:none;padding:13px 26px;border-radius:8px;">'
            f"Reply to {escape(customer_name.split(' ')[0])}</a></td></tr>"
        )

    return f"""<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN" "http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">
<html xmlns="http://www.w3.org/1999/xhtml">
<head>
<meta http-equiv="Content-Type" content="text/html; charset=UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<meta name="color-scheme" content="light only" />
<title>{escape(product_label)} enquiry — {escape(reference)}</title>
</head>
<body style="margin:0;padding:0;background:{CANVAS};">
<!-- Preheader: the grey line a client shows next to the subject. Hidden in the body itself,
     because otherwise it appears twice. -->
<div style="display:none;max-height:0;overflow:hidden;opacity:0;">
{escape(customer_name)} would like to talk about {escape(product_label.lower())} — {escape(preferred_when)}, {escape(mode_label.lower())}.
</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:{CANVAS};">
<tr><td align="center" style="padding:32px 16px;">

<table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0" style="width:600px;max-width:100%;background:#ffffff;border-radius:14px;overflow:hidden;border:1px solid {RULE};">

  <tr><td style="padding:20px 32px;background:#ffffff;border-bottom:1px solid {RULE};">
    {_logo_block(bank_name, logo_url)}
  </td></tr>

  <!-- A thin brand rule under the masthead. One decorative element, and it is the bank's
       colours rather than ours. -->
  <tr><td style="font-size:0;line-height:0;">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>
      <td style="height:3px;background:{BRAND_TEAL};font-size:0;line-height:0;">&nbsp;</td>
      <td style="height:3px;width:70px;background:{BRAND_ACCENT};font-size:0;line-height:0;">&nbsp;</td>
    </tr></table>
  </td></tr>

  <tr><td style="padding:30px 32px 8px;">
    <div style="font-family:Helvetica,Arial,sans-serif;font-size:11px;letter-spacing:0.9px;text-transform:uppercase;color:{BRAND_TEAL_DEEP};font-weight:700;">
      New adviser booking
    </div>
    <h1 style="margin:8px 0 0;font-family:Georgia,'Times New Roman',serif;font-size:25px;line-height:1.25;color:{INK};font-weight:normal;">
      {escape(customer_name)} would like to talk about {escape(product_label.lower())}
    </h1>
    <p style="margin:12px 0 0;font-family:Helvetica,Arial,sans-serif;font-size:15px;line-height:1.6;color:{INK_SOFT};">
      Hello {escape(first)} — this came through the assistant in the {escape(bank_name)} app.
      Everything they told us is below.
    </p>
  </td></tr>

  <tr><td style="padding:16px 32px 0;">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
      {''.join(rows)}
    </table>
  </td></tr>

  <tr><td style="padding:0 32px;">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
      {note_block}
      {mailto}
    </table>
  </td></tr>

  <!-- The one thing the adviser must not miss: the customer has NOT been given a time. -->
  <tr><td style="padding:24px 32px 0;">
    <div style="border:1px solid {BRAND_ACCENT}55;background:#FDF6EF;border-radius:8px;padding:13px 16px;font-family:Helvetica,Arial,sans-serif;font-size:14px;line-height:1.55;color:{INK};">
      <strong style="color:#9A4E06;">Please confirm the time with them.</strong>
      They have been told you will be in touch — no slot has been booked, and nothing is in
      anyone's calendar yet.
    </div>
  </td></tr>

  <tr><td style="padding:26px 32px 30px;">
    <div style="border-top:1px solid {RULE};padding-top:16px;font-family:Helvetica,Arial,sans-serif;font-size:12px;line-height:1.6;color:{INK_SOFT};">
      Reference <strong style="color:{INK};font-family:'SF Mono',Menlo,Consolas,monospace;">{escape(reference)}</strong>
      · Sent automatically by the {escape(bank_name)} assistant. Replying to this address will
      not reach the customer — use their details above.
    </div>
  </td></tr>

</table>
</td></tr>
</table>
</body>
</html>"""


def booking_email_text(
    *,
    bank_name: str,
    specialist_name: str,
    product_label: str,
    reference: str,
    customer_name: str,
    customer_account: str,
    customer_email: str | None,
    customer_phone: str | None,
    preferred_when: str,
    meeting_mode: str,
    office_location: str | None,
    customer_note: str | None,
) -> str:
    """The plain-text alternative. Not a stripped copy — written to read properly on its own."""
    first = (specialist_name or "there").split(" ")[0]
    lines = [
        f"Hello {first},",
        "",
        f"{customer_name} asked the {bank_name} assistant about {product_label.lower()} "
        f"and would like to speak to you.",
        "",
        f"  Reference   {reference}",
        f"  Customer    {customer_name}",
        f"  Account     {customer_account}",
    ]
    if customer_email:
        lines.append(f"  Email       {customer_email}")
    if customer_phone:
        lines.append(f"  Phone       {customer_phone}")
    if not customer_email and not customer_phone:
        lines.append("  Contact     Not on file — reach them in the app")
    lines += [
        f"  Prefers     {preferred_when}",
        f"  Meeting     {'Online' if meeting_mode == 'online' else 'In person'}",
    ]
    if meeting_mode != "online" and office_location:
        lines.append(f"  Location    {office_location}")
    if customer_note:
        lines += ["", f"What they asked: {customer_note}"]
    lines += [
        "",
        "Please confirm the time with them. They have been told you will be in touch — no slot",
        "has been booked and nothing is in anyone's calendar yet.",
        "",
        f"Sent automatically by the {bank_name} assistant. Replying to this address will not",
        "reach the customer; use their details above.",
    ]
    return "\n".join(lines)


def customer_booking_email_html(
    *,
    bank_name: str,
    logo_url: str | None,
    specialist_name: str,
    specialist_job_title: str | None,
    product_label: str,
    reference: str,
    customer_name: str,
    preferred_when: str,
    meeting_mode: str,
    office_location: str | None,
) -> str:
    """The customer's own copy — a receipt, not a forward of the staff email.

    Deliberately a different message rather than a CC. The staff email carries the customer's
    phone number, their account number and whatever they typed into the chat; CC'ing it would
    hand all of that back to them under a subject line written for somebody else, and would
    expose the specialist's direct address to anyone who can read the customer's inbox.

    It promises exactly what the assistant promised in the chat and nothing more: a request has
    been passed on, here is the reference, someone will be in touch. No time is confirmed,
    because no time has been agreed — saying "your appointment is booked" would be the one
    sentence in this whole flow that is not true.
    """
    first = (customer_name or "there").split(" ")[0]
    mode_label = "Online" if meeting_mode == "online" else "In person"
    who = escape(specialist_name)
    if specialist_job_title:
        who += f', <span style="color:{INK_SOFT};">{escape(specialist_job_title)}</span>'

    rows = [
        _row("Reference", reference, strong=True),
        _row("About", product_label),
        _row("You asked for", preferred_when),
        _row("Meeting", mode_label),
    ]
    if meeting_mode != "online" and office_location:
        rows.append(_row("Location", office_location))

    return f"""<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN" "http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">
<html xmlns="http://www.w3.org/1999/xhtml">
<head>
<meta http-equiv="Content-Type" content="text/html; charset=UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<meta name="color-scheme" content="light only" />
<title>{escape(product_label)} enquiry — {escape(reference)}</title>
</head>
<body style="margin:0;padding:0;background:{CANVAS};">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"
       style="background:{CANVAS};padding:28px 12px;">
<tr><td align="center">
<table role="presentation" width="560" cellpadding="0" cellspacing="0" border="0"
       style="width:560px;max-width:100%;background:#ffffff;border-radius:14px;
              border:1px solid {RULE};">
<tr><td style="padding:26px 30px 0;">{_logo_block(bank_name, logo_url)}</td></tr>
<tr><td style="padding:22px 30px 0;font-family:Helvetica,Arial,sans-serif;font-size:21px;
                font-weight:700;color:{INK};letter-spacing:-0.3px;">
  We've passed your request on
</td></tr>
<tr><td style="padding:12px 30px 0;font-family:Helvetica,Arial,sans-serif;font-size:15px;
                line-height:1.6;color:{INK_SOFT};">
  Hi {escape(first)} — thanks for getting in touch about {escape(product_label.lower())}.
  {who} will contact you to agree a time.
</td></tr>
<tr><td style="padding:20px 30px 0;">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">{''.join(rows)}</table>
</td></tr>
<tr><td style="padding:18px 30px 0;">
  <div style="background:{CANVAS};border-left:3px solid {BRAND_ACCENT};border-radius:0 8px 8px 0;
              padding:13px 16px;font-family:Helvetica,Arial,sans-serif;font-size:14px;
              line-height:1.55;color:{INK_SOFT};">
    Nothing is in the calendar yet. This is a request — {escape(specialist_name.split(' ')[0])}
    will confirm the actual time with you.
  </div>
</td></tr>
<tr><td style="padding:22px 30px 28px;font-family:Helvetica,Arial,sans-serif;font-size:12px;
                line-height:1.55;color:{INK_SOFT};border-top:1px solid {RULE};margin-top:10px;">
  Quote <strong style="color:{INK};">{escape(reference)}</strong> if you contact us about this.
  Sent automatically by {escape(bank_name)} — please don't reply to this address.
</td></tr>
</table>
</td></tr>
</table>
</body>
</html>"""


def customer_booking_email_text(
    *,
    bank_name: str,
    specialist_name: str,
    specialist_job_title: str | None,
    product_label: str,
    reference: str,
    customer_name: str,
    preferred_when: str,
    meeting_mode: str,
    office_location: str | None,
) -> str:
    first = (customer_name or "there").split(" ")[0]
    who = specialist_name + (f" ({specialist_job_title})" if specialist_job_title else "")
    lines = [
        f"Hi {first},",
        "",
        f"Thanks for getting in touch about {product_label.lower()}. We've passed your request",
        f"to {who}, who will contact you to agree a time.",
        "",
        f"  Reference       {reference}",
        f"  About           {product_label}",
        f"  You asked for   {preferred_when}",
        f"  Meeting         {'Online' if meeting_mode == 'online' else 'In person'}",
    ]
    if meeting_mode != "online" and office_location:
        lines.append(f"  Location        {office_location}")
    lines += [
        "",
        f"Nothing is in the calendar yet — this is a request, and {specialist_name.split(' ')[0]}",
        "will confirm the actual time with you.",
        "",
        f"Quote {reference} if you contact us about this.",
        f"Sent automatically by {bank_name} — please don't reply to this address.",
    ]
    return "\n".join(lines)


# ── Fraud incident report ────────────────────────────────────────────────────────────────────
#
# Written to be actioned from a phone at nine at night, which is when these arrive.
#
# The ordering is the decision order, not the narrative order: what was already done to contain
# it, then what the customer says happened, then the transactions that corroborate it, then how
# to reach them. A fraud manager opening this should know within one screen whether the card is
# safe and whether there is money still moving, because those are the only two questions that
# cannot wait until morning.

ALERT_RED = "#B3392E"
ALERT_WASH = "#FCEEEC"
OK_GREEN = "#1F7A5C"


def _alert_banner(headline: str, sub: str) -> str:
    return (
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        f'style="background:{ALERT_WASH};border-left:4px solid {ALERT_RED};border-radius:4px;">'
        f'<tr><td style="padding:14px 16px;font-family:Helvetica,Arial,sans-serif;">'
        f'<div style="font-size:16px;font-weight:700;color:{ALERT_RED};">{escape(headline)}</div>'
        f'<div style="font-size:14px;color:{INK};padding-top:4px;line-height:20px;">{escape(sub)}</div>'
        "</td></tr></table>"
    )


def _tx_table(transactions: list[dict]) -> str:
    """The payments the customer's account actually shows for the window they named.

    Included even when empty, with a line saying so. An absent table would read as "not
    checked"; the distinction between "we looked and found nothing" and "nobody looked" is the
    whole value of this section.
    """
    if not transactions:
        return (
            f'<p style="font-family:Helvetica,Arial,sans-serif;font-size:14px;color:{INK_SOFT};'
            f'line-height:20px;margin:0;">No payments were found on the account for the period '
            f"the customer described. The report still stands and needs a human look: the "
            f"customer may have the timing wrong, or the money may have moved somewhere this "
            f"check does not cover.</p>"
        )

    head = (
        "<tr>"
        + "".join(
            f'<th align="left" style="padding:7px 10px 7px 0;font-family:Helvetica,Arial,'
            f'sans-serif;font-size:11px;letter-spacing:0.5px;text-transform:uppercase;'
            f'color:{INK_SOFT};border-bottom:2px solid {RULE};">{escape(h)}</th>'
            for h in ("When", "Merchant", "Amount", "Decision")
        )
        + "</tr>"
    )
    body = ""
    for t in transactions:
        decision = str(t.get("decision") or "—")
        colour = ALERT_RED if decision in ("BLOCK", "DECLINE", "REQUEST_OTP", "SOFT_DECLINE") else INK
        body += (
            "<tr>"
            f'<td style="padding:9px 10px 9px 0;border-bottom:1px solid {RULE};font-family:'
            f'Helvetica,Arial,sans-serif;font-size:13px;color:{INK};white-space:nowrap;">'
            f'{escape(str(t.get("when") or ""))}</td>'
            f'<td style="padding:9px 10px 9px 0;border-bottom:1px solid {RULE};font-family:'
            f'Helvetica,Arial,sans-serif;font-size:13px;color:{INK};">'
            f'{escape(str(t.get("merchant") or "—"))}</td>'
            f'<td style="padding:9px 10px 9px 0;border-bottom:1px solid {RULE};font-family:'
            f'Helvetica,Arial,sans-serif;font-size:13px;color:{INK};font-weight:600;'
            f'white-space:nowrap;">{escape(str(t.get("amount") or ""))}</td>'
            f'<td style="padding:9px 0;border-bottom:1px solid {RULE};font-family:Helvetica,'
            f'Arial,sans-serif;font-size:13px;color:{colour};font-weight:600;">'
            f"{escape(decision)}</td>"
            "</tr>"
        )
    return (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">'
        + head + body + "</table>"
    )


def fraud_incident_email_html(
    *,
    bank_name: str,
    logo_url: str | None,
    reference: str,
    incident_label: str,
    reported_at: str,
    customer_name: str,
    customer_ref: str,
    customer_email: str | None,
    customer_phone: str | None,
    card_line: str,
    containment_done: bool,
    window_label: str,
    transactions: list[dict],
    total_at_risk: str | None,
    customer_words: str,
    console_url: str | None,
) -> str:
    rows = "".join([
        _row("Reference", reference, strong=True),
        _row("Incident", incident_label),
        _row("Reported", reported_at),
        _row("Customer", customer_name),
        _row("Customer ID", customer_ref),
        _row("Email", customer_email or "not on file"),
        _row("Phone", customer_phone or "not on file"),
        _row("Card", card_line),
        _row("Period described", window_label),
        *([_row("Value in question", total_at_risk, strong=True)] if total_at_risk else []),
    ])

    banner = _alert_banner(
        "Card secured. Case is with you." if containment_done
        else "Card NOT secured. Needs action now.",
        "The customer's card was blocked before this email was sent."
        if containment_done
        else "The assistant could not block the card. Check it before anything else.",
    )

    cta = ""
    if console_url:
        cta = (
            f'<tr><td style="padding:22px 0 0;">'
            f'<a href="{escape(console_url)}" style="display:inline-block;background:{BRAND_TEAL};'
            f'color:#ffffff;font-family:Helvetica,Arial,sans-serif;font-size:14px;font-weight:700;'
            f'text-decoration:none;padding:12px 22px;border-radius:7px;">Open the case</a>'
            "</td></tr>"
        )

    return f"""<!doctype html>
<html><body style="margin:0;padding:0;background:{CANVAS};">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"
       style="background:{CANVAS};padding:26px 12px;">
<tr><td align="center">
  <table role="presentation" width="640" cellpadding="0" cellspacing="0" border="0"
         style="width:640px;max-width:100%;background:#ffffff;border-radius:12px;
                border:1px solid {RULE};">
    <tr><td style="padding:24px 28px 0;">{_logo_block(bank_name, logo_url)}</td></tr>
    <tr><td style="padding:18px 28px 0;">
      <div style="font-family:Helvetica,Arial,sans-serif;font-size:11px;letter-spacing:1px;
                  text-transform:uppercase;color:{ALERT_RED};font-weight:700;">
        Fraud incident reported by a customer</div>
      <h1 style="font-family:Helvetica,Arial,sans-serif;font-size:23px;line-height:29px;
                 color:{INK};margin:7px 0 0;font-weight:700;">{escape(reference)}</h1>
    </td></tr>
    <tr><td style="padding:18px 28px 0;">{banner}</td></tr>
    <tr><td style="padding:22px 28px 0;">
      <div style="font-family:Helvetica,Arial,sans-serif;font-size:11px;letter-spacing:0.9px;
                  text-transform:uppercase;color:{INK_SOFT};font-weight:700;
                  padding-bottom:6px;">Case detail</div>
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
        {rows}
      </table>
    </td></tr>
    <tr><td style="padding:24px 28px 0;">
      <div style="font-family:Helvetica,Arial,sans-serif;font-size:11px;letter-spacing:0.9px;
                  text-transform:uppercase;color:{INK_SOFT};font-weight:700;
                  padding-bottom:8px;">In the customer's own words</div>
      <div style="font-family:Helvetica,Arial,sans-serif;font-size:15px;line-height:22px;
                  color:{INK};background:{CANVAS};border-radius:8px;padding:14px 16px;">
        &ldquo;{escape(customer_words)}&rdquo;</div>
    </td></tr>
    <tr><td style="padding:24px 28px 0;">
      <div style="font-family:Helvetica,Arial,sans-serif;font-size:11px;letter-spacing:0.9px;
                  text-transform:uppercase;color:{INK_SOFT};font-weight:700;
                  padding-bottom:8px;">Payments in that period</div>
      {_tx_table(transactions)}
    </td></tr>
    {cta}
    <tr><td style="padding:26px 28px 28px;">
      <p style="font-family:Helvetica,Arial,sans-serif;font-size:12px;line-height:18px;
                color:{INK_SOFT};margin:0;border-top:1px solid {RULE};padding-top:14px;">
        Raised automatically by the {escape(bank_name)} assistant when the customer reported
        this in chat. The customer has been told the fraud team has their case and will make
        contact. Quote {escape(reference)} when you do.</p>
    </td></tr>
  </table>
</td></tr></table>
</body></html>"""


def fraud_incident_email_text(
    *,
    bank_name: str,
    reference: str,
    incident_label: str,
    reported_at: str,
    customer_name: str,
    customer_ref: str,
    customer_email: str | None,
    customer_phone: str | None,
    card_line: str,
    containment_done: bool,
    window_label: str,
    transactions: list[dict],
    total_at_risk: str | None,
    customer_words: str,
    console_url: str | None,
) -> str:
    lines = [
        f"FRAUD INCIDENT REPORTED BY A CUSTOMER — {reference}",
        "",
        ("CARD SECURED. The customer's card was blocked before this was sent."
         if containment_done
         else "CARD NOT SECURED. The assistant could not block the card. Check it first."),
        "",
        f"Incident:          {incident_label}",
        f"Reported:          {reported_at}",
        f"Customer:          {customer_name}",
        f"Customer ID:       {customer_ref}",
        f"Email:             {customer_email or 'not on file'}",
        f"Phone:             {customer_phone or 'not on file'}",
        f"Card:              {card_line}",
        f"Period described:  {window_label}",
    ]
    if total_at_risk:
        lines.append(f"Value in question: {total_at_risk}")
    lines += ["", "IN THE CUSTOMER'S OWN WORDS", f'  "{customer_words}"', "", "PAYMENTS IN THAT PERIOD"]
    if transactions:
        for t in transactions:
            lines.append(
                f"  {t.get('when','')}  {str(t.get('merchant') or '—')[:28]:<28}"
                f"  {t.get('amount','')}  {t.get('decision') or '—'}"
            )
    else:
        lines.append("  None found for that period. Still needs a human look.")
    if console_url:
        lines += ["", f"Open the case: {console_url}"]
    lines += [
        "",
        f"Raised automatically by the {bank_name} assistant. The customer has been told the "
        f"fraud team has their case and will make contact. Quote {reference}.",
    ]
    return "\n".join(lines)
