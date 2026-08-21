from __future__ import annotations

import calendar
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Customer, FraudScore, FraudOutcome, TenantBank, Transaction


Decision = Literal["APPROVE", "LIMITED_APPROVAL", "REQUEST_OTP", "BLOCK"]


DECISION_NORM: dict[str, Decision] = {
    "REQUEST_OT": "REQUEST_OTP",
    "LIMITED_AP": "LIMITED_APPROVAL",
    # Fraud engine may emit SOFT_DECLINE; stored truncated to 10 chars.
    # Treat it as OTP-required for customer-facing analytics.
    "SOFT_DECLI": "REQUEST_OTP",
}


def normalize_decision(value: str | None) -> Decision | None:
    if not value:
        return None
    v = str(value).strip().upper()
    if not v:
        return None
    return DECISION_NORM.get(v, v)  # type: ignore[return-value]


@dataclass(frozen=True)
class TimeRange:
    start: datetime | None = None
    end: datetime | None = None


def parse_time_range(
    *,
    time_range_key: str | None,
    tz_name: str | None = None,
    now: datetime | None = None,
) -> TimeRange:
    tz = ZoneInfo(tz_name or "Africa/Accra")
    n = (now or datetime.now(timezone.utc)).astimezone(tz)
    r = (time_range_key or "").strip().lower()
    # Explicit two-date key, e.g. "between 2026-03-01 and 2026-03-10". The chat flow and the
    # statement-PDF token both carry the range as this string, so it has to round-trip: without
    # it, a customer who asked for March got a PDF of the last seven days, because an
    # unrecognised key fell through to the default window at the bottom of this function.
    mb = re.fullmatch(r"between\s+(\d{4}-\d{2}-\d{2})\s+and\s+(\d{4}-\d{2}-\d{2})", r)
    if mb:
        try:
            start_local = datetime.fromisoformat(mb.group(1)).replace(tzinfo=tz)
            # Inclusive of the end date: "between the 1st and the 10th" includes the 10th.
            end_local = datetime.fromisoformat(mb.group(2)).replace(tzinfo=tz) + timedelta(days=1)
            return TimeRange(start=start_local.astimezone(timezone.utc), end=end_local.astimezone(timezone.utc))
        except ValueError:
            pass
    if r in ("today", "todays", "day"):
        start_local = datetime(n.year, n.month, n.day, tzinfo=tz)
        return TimeRange(start=start_local.astimezone(timezone.utc), end=n.astimezone(timezone.utc))
    if r in ("yesterday",):
        start_local = datetime(n.year, n.month, n.day, tzinfo=tz) - timedelta(days=1)
        end_local = datetime(n.year, n.month, n.day, tzinfo=tz)
        return TimeRange(start=start_local.astimezone(timezone.utc), end=end_local.astimezone(timezone.utc))
    if r in ("this_week", "week", "last_7d", "7d"):
        return TimeRange(start=(n - timedelta(days=7)).astimezone(timezone.utc), end=n.astimezone(timezone.utc))
    if r.startswith("last_") and r.endswith("d"):
        # last_3d, last_14d, etc
        try:
            days = int(r.removeprefix("last_").removesuffix("d"))
            days = max(1, min(days, 365))
            return TimeRange(start=(n - timedelta(days=days)).astimezone(timezone.utc), end=n.astimezone(timezone.utc))
        except ValueError:
            return TimeRange(start=(n - timedelta(days=7)).astimezone(timezone.utc), end=n.astimezone(timezone.utc))
    if r in ("since_monday", "since monday"):
        # Start at most recent Monday 00:00 in bank timezone
        start_local = datetime(n.year, n.month, n.day, tzinfo=tz)
        start_local = start_local - timedelta(days=start_local.weekday())
        return TimeRange(start=start_local.astimezone(timezone.utc), end=n.astimezone(timezone.utc))
    if r in ("this_month", "month", "last_30d", "30d"):
        return TimeRange(start=(n - timedelta(days=30)).astimezone(timezone.utc), end=n.astimezone(timezone.utc))
    if r in ("all", "", "lifetime"):
        return TimeRange(start=None, end=n.astimezone(timezone.utc))
    if r in ("recent",):
        return TimeRange(start=None, end=n.astimezone(timezone.utc))
    # Unknown → treat as last 7 days to avoid huge scans.
    return TimeRange(start=(n - timedelta(days=7)).astimezone(timezone.utc), end=n.astimezone(timezone.utc))


@dataclass(frozen=True)
class ParsedRange:
    """A time window a customer described in their own words.

    ``key`` is the canonical form the rest of the system already speaks (it round-trips
    through ``parse_time_range`` and into the PDF-statement token), and ``label`` is how
    the window is named back to the customer so they can see what was understood.
    """

    range: TimeRange
    key: str
    label: str


_MONTHS = {
    m.lower(): i
    for i, m in enumerate(calendar.month_name)
    if m
}
_MONTHS.update({m.lower(): i for i, m in enumerate(calendar.month_abbr) if m})

_UNIT_DAYS = {"day": 1, "days": 1, "week": 7, "weeks": 7, "month": 30, "months": 30, "year": 365, "years": 365}

# Words that mean "the most recent one" rather than a window. A customer saying "my last
# transaction" is not describing a period at all, so it is reported separately and the
# caller narrows to a single row instead of guessing at a range.
_LATEST_WORDS = (
    "latest",
    "last one",
    "most recent",
    "recent one",
    "the last",
    "my last",
    "newest",
    "just now",
    "a moment ago",
)


def _day_bounds(day: datetime, tz: ZoneInfo) -> TimeRange:
    start = datetime(day.year, day.month, day.day, tzinfo=tz)
    return TimeRange(start=start.astimezone(timezone.utc), end=(start + timedelta(days=1)).astimezone(timezone.utc))


def wants_latest_only(message: str) -> bool:
    """True when the customer asked for their most recent transaction, not a period."""
    t = " ".join((message or "").lower().split())
    if not t:
        return False
    # "last week"/"last month"/"last 3 days" are ranges, not "the latest one" — so a
    # trailing period word disqualifies the phrase even though it starts with "last".
    if re.search(r"\blast\s+(\d+\s+)?(day|days|week|weeks|month|months|year|years)\b", t):
        return False
    return any(w in t for w in _LATEST_WORDS)


def parse_natural_range(
    message: str,
    *,
    tz_name: str | None = None,
    now: datetime | None = None,
) -> ParsedRange | None:
    """Read a date window out of ordinary customer language.

    Returns ``None`` when the message names no period — which is the signal for the
    assistant to *ask* rather than silently defaulting to "this week". Defaulting was the
    old behaviour and it is worse than asking: a customer looking for a payment from March
    was shown an empty list for the last seven days and concluded the payment was missing.

    Everything is resolved in the bank's timezone, so "today" means the customer's today.
    """
    if not message:
        return None
    tz = ZoneInfo(tz_name or "Africa/Accra")
    n = (now or datetime.now(timezone.utc)).astimezone(tz)
    t = " ".join(re.sub(r"[^a-z0-9/\-\s]", " ", message.lower()).split())
    if not t:
        return None

    # --- Explicit two-ended ranges: "between 2026-03-01 and 2026-03-10" ---------------
    m = re.search(r"(?:between|from)\s+(\d{4}-\d{2}-\d{2})\s+(?:and|to|until|till)\s+(\d{4}-\d{2}-\d{2})", t)
    if m:
        try:
            s = datetime.fromisoformat(m.group(1)).replace(tzinfo=tz)
            e = datetime.fromisoformat(m.group(2)).replace(tzinfo=tz) + timedelta(days=1)
            return ParsedRange(
                TimeRange(start=s.astimezone(timezone.utc), end=e.astimezone(timezone.utc)),
                f"between {m.group(1)} and {m.group(2)}",
                f"{m.group(1)} to {m.group(2)}",
            )
        except ValueError:
            pass

    # --- A single named day: "on 2026-07-18", "18 July", "July 18", "18/07/2026" ------
    m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", t)
    if m:
        try:
            day = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=tz)
            return ParsedRange(_day_bounds(day, tz), f"between {m.group(0)} and {m.group(0)}", m.group(0))
        except ValueError:
            pass

    m = re.search(r"\b(\d{1,2})[/\-](\d{1,2})[/\-](\d{2,4})\b", t)
    if m:
        # Day-first, matching how dates are written across the bank's markets.
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        y = y + 2000 if y < 100 else y
        try:
            day = datetime(y, mo, d, tzinfo=tz)
            iso = day.strftime("%Y-%m-%d")
            return ParsedRange(_day_bounds(day, tz), f"between {iso} and {iso}", day.strftime("%d %b %Y"))
        except ValueError:
            pass

    month_names = "|".join(sorted(_MONTHS.keys(), key=len, reverse=True))
    m = re.search(rf"\b(\d{{1,2}})\s+({month_names})\b(?:\s+(\d{{4}}))?", t) or re.search(
        rf"\b({month_names})\s+(\d{{1,2}})\b(?:[,\s]+(\d{{4}}))?", t
    )
    if m:
        groups = m.groups()
        if groups[0] in _MONTHS:
            mo, d, y = _MONTHS[groups[0]], int(groups[1]), int(groups[2] or n.year)
        else:
            d, mo, y = int(groups[0]), _MONTHS[groups[1]], int(groups[2] or n.year)
        try:
            day = datetime(y, mo, d, tzinfo=tz)
            iso = day.strftime("%Y-%m-%d")
            return ParsedRange(_day_bounds(day, tz), f"between {iso} and {iso}", day.strftime("%d %b %Y"))
        except ValueError:
            pass

    # --- A whole named month: "in March", "July 2026", "last month" -------------------
    m = re.search(rf"\b({month_names})\b(?:\s+(\d{{4}}))?", t)
    if m and not re.search(r"\d{1,2}\s*$", t.split(m.group(1))[0][-4:] if m.group(1) in t else ""):
        mo = _MONTHS[m.group(1)]
        y = int(m.group(2)) if m.group(2) else n.year
        # An unqualified month that hasn't happened yet this year means last year's.
        if not m.group(2) and mo > n.month:
            y -= 1
        start = datetime(y, mo, 1, tzinfo=tz)
        end = datetime(y + (mo == 12), (mo % 12) + 1, 1, tzinfo=tz)
        iso_s, iso_e = start.strftime("%Y-%m-%d"), (end - timedelta(days=1)).strftime("%Y-%m-%d")
        return ParsedRange(
            TimeRange(start=start.astimezone(timezone.utc), end=end.astimezone(timezone.utc)),
            f"between {iso_s} and {iso_e}",
            start.strftime("%B %Y"),
        )

    # --- Relative windows -------------------------------------------------------------
    if "today" in t:
        return ParsedRange(parse_time_range(time_range_key="today", tz_name=tz_name, now=now), "today", "today")
    if "yesterday" in t:
        return ParsedRange(
            parse_time_range(time_range_key="yesterday", tz_name=tz_name, now=now), "yesterday", "yesterday"
        )

    m = re.search(rf"\b(?:last|past|previous)\s+(\d{{1,3}})\s+({'|'.join(_UNIT_DAYS)})\b", t)
    if m:
        days = max(1, min(int(m.group(1)) * _UNIT_DAYS[m.group(2)], 365 * 3))
        return ParsedRange(
            parse_time_range(time_range_key=f"last_{days}d", tz_name=tz_name, now=now),
            f"last_{days}d",
            f"the last {m.group(1)} {m.group(2)}",
        )

    if re.search(r"\blast\s+month\b", t):
        mo = 12 if n.month == 1 else n.month - 1
        y = n.year - 1 if n.month == 1 else n.year
        start = datetime(y, mo, 1, tzinfo=tz)
        end = datetime(y + (mo == 12), (mo % 12) + 1, 1, tzinfo=tz)
        iso_s, iso_e = start.strftime("%Y-%m-%d"), (end - timedelta(days=1)).strftime("%Y-%m-%d")
        return ParsedRange(
            TimeRange(start=start.astimezone(timezone.utc), end=end.astimezone(timezone.utc)),
            f"between {iso_s} and {iso_e}",
            start.strftime("%B %Y"),
        )
    if re.search(r"\blast\s+week\b", t):
        monday_this = datetime(n.year, n.month, n.day, tzinfo=tz) - timedelta(days=n.weekday())
        start, end = monday_this - timedelta(days=7), monday_this
        iso_s, iso_e = start.strftime("%Y-%m-%d"), (end - timedelta(days=1)).strftime("%Y-%m-%d")
        return ParsedRange(
            TimeRange(start=start.astimezone(timezone.utc), end=end.astimezone(timezone.utc)),
            f"between {iso_s} and {iso_e}",
            "last week",
        )
    if re.search(r"\b(this|current)\s+week\b", t) or "since monday" in t or "past week" in t:
        return ParsedRange(
            parse_time_range(time_range_key="since_monday", tz_name=tz_name, now=now), "since_monday", "this week"
        )
    if re.search(r"\b(this|current)\s+month\b", t):
        start = datetime(n.year, n.month, 1, tzinfo=tz)
        return ParsedRange(
            TimeRange(start=start.astimezone(timezone.utc), end=n.astimezone(timezone.utc)),
            "this_month",
            "this month",
        )
    if re.search(r"\b(this|current)\s+year\b", t):
        start = datetime(n.year, 1, 1, tzinfo=tz)
        return ParsedRange(
            TimeRange(start=start.astimezone(timezone.utc), end=n.astimezone(timezone.utc)),
            "last_365d",
            f"{n.year} so far",
        )
    if re.search(r"\b(last|past)\s+(\d+\s+)?(week|fortnight)\b", t):
        return ParsedRange(parse_time_range(time_range_key="last_7d", tz_name=tz_name, now=now), "last_7d", "the last 7 days")
    if re.search(r"\b(everything|all of it|all time|any time|anytime|whole history|entire history|ever|since i joined|since i opened|from the start|all my transactions)\b", t):
        return ParsedRange(parse_time_range(time_range_key="all", tz_name=tz_name, now=now), "all", "your full history")

    # Bare "this week"/"a week"/"7 days" without a leading qualifier.
    m = re.search(rf"\b(\d{{1,3}})\s+({'|'.join(_UNIT_DAYS)})\b", t)
    if m:
        days = max(1, min(int(m.group(1)) * _UNIT_DAYS[m.group(2)], 365 * 3))
        return ParsedRange(
            parse_time_range(time_range_key=f"last_{days}d", tz_name=tz_name, now=now),
            f"last_{days}d",
            f"the last {m.group(1)} {m.group(2)}",
        )
    return None


async def resolve_customer_or_404(
    db: AsyncSession,
    bank: TenantBank,
    external_customer_id: str,
) -> Customer:
    result = await db.execute(
        select(Customer).where(
            Customer.tenant_id == bank.id,
            Customer.external_id == external_customer_id,
        )
    )
    customer = result.scalar_one_or_none()
    if customer is None:
        from fastapi import HTTPException

        raise HTTPException(status_code=404, detail="Customer not found")
    return customer


# Hard ceiling on rows returned for a chat listing or an API page. Deliberately low: these
# results are read on a phone, and an unbounded list is a slow query nobody reads.
DEFAULT_MAX_ROWS = 200

# Ceiling for a generated statement, which is a document rather than a list. A 12-month
# statement on an active account runs to hundreds of rows, and silently returning only the
# newest 200 would produce a statement that looks complete and is not — the worst possible
# failure for a document a customer may hand to a landlord or an embassy.
STATEMENT_MAX_ROWS = 2000


async def list_customer_transactions(
    *,
    db: AsyncSession,
    bank: TenantBank,
    customer: Customer,
    time_range: TimeRange,
    limit: int = 50,
    offset: int = 0,
    decision_in: list[Decision] | None = None,
    max_rows: int = DEFAULT_MAX_ROWS,
    category: str | None = None,
    merchant_query: str | None = None,
) -> list[dict]:
    stmt = (
        select(
            Transaction.external_tx_id,
            Transaction.amount,
            Transaction.currency,
            Transaction.merchant_name,
            Transaction.merchant_category,
            Transaction.channel,
            Transaction.status,
            Transaction.tx_timestamp,
            FraudScore.decision,
            FraudScore.ensemble_score,
        )
        .outerjoin(FraudScore, FraudScore.transaction_id == Transaction.id)
        .where(
            Transaction.tenant_id == bank.id,
            Transaction.customer_id == customer.id,
        )
        .order_by(Transaction.tx_timestamp.desc())
        .limit(max(1, min(int(limit), int(max_rows))))
    )
    if offset:
        stmt = stmt.offset(max(0, int(offset)))
    if time_range.start is not None:
        stmt = stmt.where(Transaction.tx_timestamp >= time_range.start)
    if time_range.end is not None:
        stmt = stmt.where(Transaction.tx_timestamp <= time_range.end)
    stmt = _apply_merchant_filters(stmt, category=category, merchant_query=merchant_query)

    rows = (await db.execute(stmt)).all()
    out: list[dict] = []
    for ext_tx_id, amount, currency, merchant_name, merchant_category, channel, status, ts, decision, ensemble_score in rows:
        dec = normalize_decision(decision)
        if decision_in and dec not in decision_in:
            continue
        out.append(
            {
                "transaction_id": ext_tx_id,
                "amount": float(amount),
                "currency": currency,
                "merchant": merchant_name,
                "merchant_category": merchant_category,
                "channel": channel,
                "status": status,
                "timestamp": ts.isoformat() if ts else None,
                "model_decision": dec,
                "fraud_score": float(ensemble_score) if ensemble_score is not None else None,
            }
        )
    return out


def _apply_merchant_filters(stmt, *, category: str | None, merchant_query: str | None):
    """Narrow a transaction query to a category and/or a merchant name.

    Merchant matching is a case-insensitive substring across name and id, because a customer
    types "MTN" and the feed holds "MTN GHANA ACCRA" or "MTN-MOMO-4471". Anchoring on equality
    would match almost nothing real.
    """
    if category:
        stmt = stmt.where(func.lower(Transaction.merchant_category) == category.strip().lower())
    if merchant_query:
        like = f"%{merchant_query.strip().lower()}%"
        stmt = stmt.where(
            or_(
                func.lower(func.coalesce(Transaction.merchant_name, "")).like(like),
                func.lower(func.coalesce(Transaction.merchant_id, "")).like(like),
            )
        )
    return stmt


async def tenant_spend_categories(
    db: AsyncSession, bank: TenantBank, customer: Customer | None = None
) -> list[str]:
    """Categories that actually appear in this bank's data, most common first.

    Read from the data rather than from a fixed list, so the assistant only ever offers
    categories the customer really has transactions in — and so a bank with its own taxonomy
    works without a code change.
    """
    stmt = (
        select(Transaction.merchant_category, func.count(1))  # pylint: disable=not-callable
        .where(Transaction.tenant_id == bank.id, Transaction.merchant_category.isnot(None))
        .group_by(Transaction.merchant_category)
        .order_by(func.count(1).desc())  # pylint: disable=not-callable
        .limit(40)
    )
    if customer is not None:
        stmt = stmt.where(Transaction.customer_id == customer.id)
    rows = (await db.execute(stmt)).all()
    return [str(r[0]).strip().lower() for r in rows if r[0]]


async def customer_spend_summary(
    *,
    db: AsyncSession,
    bank: TenantBank,
    customer: Customer,
    time_range: TimeRange,
    category: str | None = None,
    merchant_query: str | None = None,
) -> dict:
    """How much this customer spent in a period, optionally narrowed to a category or merchant.

    Returns the total, the count, the currency and a per-category breakdown. Currency is taken
    from the rows rather than assumed: a total is meaningless without one, and mixing
    currencies into a single sum would produce a confidently wrong number, so the dominant
    currency is reported along with a flag when the period is genuinely mixed.
    """
    base = select(
        func.coalesce(func.sum(Transaction.amount), 0),
        func.count(1),  # pylint: disable=not-callable
    ).where(
        Transaction.tenant_id == bank.id,
        Transaction.customer_id == customer.id,
    )
    if time_range.start is not None:
        base = base.where(Transaction.tx_timestamp >= time_range.start)
    if time_range.end is not None:
        base = base.where(Transaction.tx_timestamp <= time_range.end)
    base = _apply_merchant_filters(base, category=category, merchant_query=merchant_query)
    total, count = (await db.execute(base)).one()

    # Currency mix
    cur_stmt = (
        select(Transaction.currency, func.count(1), func.coalesce(func.sum(Transaction.amount), 0))  # pylint: disable=not-callable
        .where(Transaction.tenant_id == bank.id, Transaction.customer_id == customer.id)
        .group_by(Transaction.currency)
        .order_by(func.count(1).desc())  # pylint: disable=not-callable
    )
    if time_range.start is not None:
        cur_stmt = cur_stmt.where(Transaction.tx_timestamp >= time_range.start)
    if time_range.end is not None:
        cur_stmt = cur_stmt.where(Transaction.tx_timestamp <= time_range.end)
    cur_stmt = _apply_merchant_filters(cur_stmt, category=category, merchant_query=merchant_query)
    cur_rows = (await db.execute(cur_stmt)).all()
    currencies = [(str(c), int(n), float(s)) for c, n, s in cur_rows if c]

    # Per-category breakdown, only when the caller has not already filtered to one.
    by_category: list[tuple[str, int, float]] = []
    if not category:
        # Group on the raw column and fold NULL into "uncategorised" in Python. Grouping on
        # coalesce(col, 'literal') renders the fallback as a bind parameter in the SELECT and
        # again in the GROUP BY, and PostgreSQL will not treat two placeholders as the same
        # expression — it rejects the query with "must appear in the GROUP BY clause".
        cat_stmt = (
            select(
                Transaction.merchant_category,
                func.count(1),  # pylint: disable=not-callable
                func.coalesce(func.sum(Transaction.amount), 0),
            )
            .where(Transaction.tenant_id == bank.id, Transaction.customer_id == customer.id)
            .group_by(Transaction.merchant_category)
            .order_by(func.coalesce(func.sum(Transaction.amount), 0).desc())
            .limit(6)
        )
        if time_range.start is not None:
            cat_stmt = cat_stmt.where(Transaction.tx_timestamp >= time_range.start)
        if time_range.end is not None:
            cat_stmt = cat_stmt.where(Transaction.tx_timestamp <= time_range.end)
        cat_stmt = _apply_merchant_filters(cat_stmt, category=None, merchant_query=merchant_query)
        by_category = [
            (str(c).lower() if c else "uncategorised", int(n), float(s))
            for c, n, s in (await db.execute(cat_stmt)).all()
        ]

    return {
        "total": float(total or 0.0),
        "count": int(count or 0),
        "currency": currencies[0][0] if currencies else None,
        "mixed_currency": len(currencies) > 1,
        "currencies": currencies,
        "by_category": by_category,
    }


async def customer_transaction_stats(
    *,
    db: AsyncSession,
    bank: TenantBank,
    customer: Customer,
    time_range: TimeRange,
    category: str | None = None,
    merchant_query: str | None = None,
) -> dict:
    """Counts of a customer's transactions in a period, split by what fraud decided.

    ``category`` / ``merchant_query`` narrow the figures to one kind of spending, and default
    to None so every existing caller gets the unfiltered totals it already expected.

    Both queries below are filtered identically. They must be: ``total`` is the denominator
    that ``scored_transactions`` is read against, so filtering one and not the other would
    report "3 of 512 flagged" where the 512 counted every category the customer has — a ratio
    that looks precise and means nothing.
    """
    # Total transactions (scored or not)
    base = select(func.count(1)).select_from(Transaction).where(  # pylint: disable=not-callable
        Transaction.tenant_id == bank.id,
        Transaction.customer_id == customer.id,
    )
    if time_range.start is not None:
        base = base.where(Transaction.tx_timestamp >= time_range.start)
    if time_range.end is not None:
        base = base.where(Transaction.tx_timestamp <= time_range.end)
    base = _apply_merchant_filters(base, category=category, merchant_query=merchant_query)
    total = int((await db.execute(base)).scalar() or 0)

    # Scored decisions only
    stmt = (
        select(FraudScore.decision, func.count(1))  # pylint: disable=not-callable
        .select_from(Transaction)
        .join(FraudScore, FraudScore.transaction_id == Transaction.id)
        .where(
            Transaction.tenant_id == bank.id,
            Transaction.customer_id == customer.id,
        )
        .group_by(FraudScore.decision)
    )
    if time_range.start is not None:
        stmt = stmt.where(Transaction.tx_timestamp >= time_range.start)
    if time_range.end is not None:
        stmt = stmt.where(Transaction.tx_timestamp <= time_range.end)
    stmt = _apply_merchant_filters(stmt, category=category, merchant_query=merchant_query)

    rows = (await db.execute(stmt)).all()
    by_decision: dict[str, int] = {}
    scored_total = 0
    for decision, cnt in rows:
        dec = normalize_decision(decision) or "UNKNOWN"
        c = int(cnt or 0)
        scored_total += c
        by_decision[str(dec)] = by_decision.get(str(dec), 0) + c

    fraud_like = by_decision.get("BLOCK", 0) + by_decision.get("REQUEST_OTP", 0)

    return {
        "total_transactions": total,
        "scored_transactions": scored_total,
        "by_decision": by_decision,
        "fraud_like_transactions": fraud_like,
    }


async def fetch_customer_transaction_detail(
    *,
    db: AsyncSession,
    bank: TenantBank,
    customer: Customer,
    ref: str,
) -> dict[str, Any] | None:
    """
    Resolve a transaction for this customer by external_tx_id or internal Transaction.id (UUID).
    Returns a dict safe for customer-facing summaries, or None if not found / wrong customer.
    """
    raw = (ref or "").strip()
    if not raw:
        return None

    conds = [Transaction.external_tx_id == raw]
    try:
        uid = uuid.UUID(raw)
        conds.append(Transaction.id == uid)
    except (ValueError, TypeError):
        pass

    stmt_tx = (
        select(Transaction)
        .where(
            Transaction.tenant_id == bank.id,
            Transaction.customer_id == customer.id,
            or_(*conds),
        )
        .limit(1)
    )
    tx = (await db.execute(stmt_tx)).scalar_one_or_none()
    if tx is None:
        return None

    fscore = (
        await db.execute(
            select(FraudScore)
            .where(FraudScore.transaction_id == tx.id)
            .order_by(FraudScore.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()

    foutcome = (
        await db.execute(
            select(FraudOutcome)
            .where(FraudOutcome.transaction_id == tx.id)
            .order_by(FraudOutcome.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()

    dec = normalize_decision(fscore.decision) if fscore else None
    reasons: list[str] = []
    if fscore and fscore.reason_codes:
        reasons = [str(r) for r in fscore.reason_codes[:8]]

    return {
        "internal_id": str(tx.id),
        "external_tx_id": tx.external_tx_id,
        "amount": float(tx.amount),
        "currency": tx.currency,
        "merchant_name": tx.merchant_name,
        "merchant_category": tx.merchant_category,
        "merchant_id": tx.merchant_id,
        "channel": tx.channel,
        "location_country": tx.location_country,
        "status": tx.status,
        "timestamp": tx.tx_timestamp.isoformat() if tx.tx_timestamp else None,
        "model_decision": dec,
        "fraud_score": float(fscore.ensemble_score) if fscore and fscore.ensemble_score is not None else None,
        "model_confidence": fscore.confidence if fscore else None,
        "lgbm_score": float(fscore.lgbm_score) if fscore and fscore.lgbm_score is not None else None,
        "rule_score": float(fscore.rule_score) if fscore and fscore.rule_score is not None else None,
        "reason_codes": reasons,
        "outcome_classification": foutcome.classification if foutcome else None,
        "outcome_source": foutcome.source if foutcome else None,
    }

