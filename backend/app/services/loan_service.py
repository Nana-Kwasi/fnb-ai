"""Loan products, repayment estimates, and taking an application.

The line this module holds
--------------------------
The assistant may **explain** and **estimate**. It may not **decide**. Those are different acts
and only the first two belong in software a customer talks to:

* Explaining a product is reading out what the bank published. Safe.
* Estimating a repayment is arithmetic on a rate and a term the bank set. Safe, and useful —
  it is the single question every borrower actually has.
* Deciding whether someone qualifies is a credit decision. It needs income, existing
  commitments, and a credit file, none of which this platform holds, and getting it wrong in
  either direction is a real harm: a customer told "you qualify" who is then declined has been
  misled by their bank, and one told "you don't" may never apply for something they would have
  got.

So eligibility here is a **pre-check, not a decision**. It tests only the criteria that can be
checked against data actually present — the amount against the product's own limits, the term
against its range, how long the customer has banked here — and it names the criteria it cannot
check rather than passing over them silently. The wording never says qualified or approved.

Every threshold is per-tenant configuration in `loan_products`. None of it is in this file,
because a platform whose lending rules are hardcoded is a platform with one bank's rules in it.
"""
from __future__ import annotations

import secrets
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Customer, TenantBank
from app.models.loan import LoanApplication, LoanProduct, STATUS_SUBMITTED

# Same alphabet as the other customer-facing references: no O/0/I/1, because these get read
# down a phone line.
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _reference() -> str:
    return f"LN-{''.join(secrets.choice(_ALPHABET) for _ in range(6))}"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def monthly_repayment(
    principal: Decimal | float, annual_rate_pct: Decimal | float | None, term_months: int
) -> Decimal | None:
    """The standard amortised monthly payment, or None when it cannot be computed.

    Returns None rather than a number whenever an input is missing — a bank that quotes its rate
    only on application must not have one invented for it, and "we'll confirm the rate" is a
    real answer where a fabricated 15% is a lie with a decimal point.

    Zero-rate products are handled as a plain division rather than by the formula, which divides
    by zero there.
    """
    try:
        p = Decimal(str(principal))
        n = int(term_months)
    except (TypeError, ValueError):
        return None
    if p <= 0 or n <= 0:
        return None
    if annual_rate_pct is None:
        return None
    try:
        annual = Decimal(str(annual_rate_pct))
    except (TypeError, ValueError):
        return None

    if annual == 0:
        return (p / n).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    r = annual / Decimal(1200)  # nominal annual percentage → monthly fraction
    factor = (Decimal(1) + r) ** n
    payment = p * r * factor / (factor - Decimal(1))
    return payment.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def total_cost(monthly: Decimal | None, term_months: int, principal: Decimal | float) -> Decimal | None:
    """What the borrowing costs over the whole term, above the amount advanced."""
    if monthly is None:
        return None
    try:
        return (monthly * term_months - Decimal(str(principal))).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    except (TypeError, ValueError):
        return None


@dataclass
class PreCheck:
    """The result of testing what can be tested. Never a decision."""

    product: LoanProduct
    amount: Decimal
    term_months: int | None
    #: Criteria that were checked and passed.
    passed: list[str] = field(default_factory=list)
    #: Criteria that were checked and failed. These are facts, not refusals.
    failed: list[str] = field(default_factory=list)
    #: Criteria the bank states that this platform has no data to check.
    unchecked: list[str] = field(default_factory=list)
    monthly: Decimal | None = None
    fee: Decimal | None = None

    @property
    def blocked(self) -> bool:
        """True when something the bank itself publishes rules this request out."""
        return bool(self.failed)


async def list_products(db: AsyncSession, tenant_id: uuid.UUID) -> list[LoanProduct]:
    return list(
        (
            await db.execute(
                select(LoanProduct)
                .where(LoanProduct.tenant_id == tenant_id, LoanProduct.is_active.is_(True))
                .order_by(LoanProduct.name)
            )
        ).scalars().all()
    )


async def find_product(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    hint: str | None,
    amount: Decimal | None = None,
) -> LoanProduct | None:
    """The product the customer's words point at, or the only one, or None.

    Falling back to "the only one" matters: most banks on this platform will have a single
    personal loan, and asking a customer which loan product they mean when there is one is the
    kind of question that makes software feel like a form.

    Two rules keep the matching honest when there are several:

    **Only distinguishing words count.** Every product here is called something "loan", so
    matching on any word of the name made "can I get a 20,000 loan" select whichever product
    sorted first — a customer asking for twenty thousand was told the smallest home loan is
    fifty. A word shared by more than one product identifies none of them.

    **Then the amount decides.** If they named a figure and exactly one product lends it, that
    is the product they mean, whatever they called it. If the figure is above every ceiling, the
    largest product is returned so the pre-check can say plainly what the ceiling is, rather
    than falling back to a menu that does not answer the question.
    """
    products = await list_products(db, tenant_id)
    if not products:
        return None
    if len(products) == 1:
        return products[0]

    t = " ".join(str(hint or "").lower().split())
    if t:
        # Words that appear in more than one product's name cannot tell them apart.
        counts: dict[str, int] = {}
        for p in products:
            for w in {w for w in p.name.lower().split() if len(w) > 3}:
                counts[w] = counts.get(w, 0) + 1
        for p in products:
            distinctive = [
                w for w in p.name.lower().split() if len(w) > 3 and counts.get(w, 0) == 1
            ]
            if distinctive and any(w in t for w in distinctive):
                return p
            if p.product_key.lower().replace("_", " ") in t:
                return p

    if amount is not None:
        # Narrow by the kind of borrowing they named before comparing amounts. "Can I get a
        # 20,000 loan" fits both the personal loan and the overdraft on amount alone, and
        # returning None there sent the customer back a menu they had already read. A shared
        # word cannot pick between two products but it can rule out a third.
        if t:
            named = [
                p for p in products
                if any(w in t for w in p.name.lower().split() if len(w) > 3)
                or p.product_key.lower().replace("_", " ") in t
            ]
            if named:
                products = named
        fits = [
            p for p in products
            if (p.min_amount is None or amount >= p.min_amount)
            and (p.max_amount is None or amount <= p.max_amount)
        ]
        if len(fits) == 1:
            return fits[0]
        if not fits:
            # Above (or below) everything on offer. Hand back the largest so the customer is
            # told the actual ceiling instead of being shown a list again.
            with_max = [p for p in products if p.max_amount is not None]
            if with_max:
                return max(with_max, key=lambda p: p.max_amount)
    return None


async def _months_as_customer(db: AsyncSession, customer: Customer | None) -> int | None:
    if customer is None or customer.created_at is None:
        return None
    created = customer.created_at
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    return max(0, int((_now() - created).days // 30))


async def pre_check(
    db: AsyncSession,
    *,
    bank: TenantBank,
    customer: Customer | None,
    product: LoanProduct,
    amount: Decimal | float,
    term_months: int | None = None,
) -> PreCheck:
    """Test what can be tested. Everything else is named, not assumed."""
    amt = Decimal(str(amount))
    term = term_months or product.min_term_months or product.max_term_months
    out = PreCheck(product=product, amount=amt, term_months=term)

    cur = product.currency or ""
    if product.min_amount is not None and amt < product.min_amount:
        out.failed.append(
            f"the smallest {product.name.lower()} is {float(product.min_amount):,.0f} {cur}".strip()
        )
    elif product.max_amount is not None and amt > product.max_amount:
        out.failed.append(
            f"the largest {product.name.lower()} is {float(product.max_amount):,.0f} {cur}".strip()
        )
    elif product.min_amount is not None or product.max_amount is not None:
        out.passed.append(f"{float(amt):,.0f} {cur}".strip() + " is within the amount we lend")

    if term and product.max_term_months and term > product.max_term_months:
        out.failed.append(f"the longest term is {product.max_term_months} months")
    elif term and product.min_term_months and term < product.min_term_months:
        out.failed.append(f"the shortest term is {product.min_term_months} months")

    # Tenure is reported, never used to rule anybody out.
    #
    # `customers.created_at` is when *this platform* first saw the person — an import date, or
    # the moment they first opened the chat. It is not when they joined the bank. A customer of
    # fifteen years who was imported last week reads as zero months here, and blocking them on
    # that would be the assistant refusing a loan on the strength of our own row-creation
    # timestamp. So a tenure the bank requires is stated as something the team will confirm,
    # and only counted in the customer's favour when our record already clears the bar.
    months = await _months_as_customer(db, customer)
    if product.min_months_as_customer:
        if months is not None and months >= product.min_months_as_customer:
            out.passed.append(f"you have banked with us for about {months} months")
        else:
            out.unchecked.append(
                f"having banked with us for {product.min_months_as_customer} months"
            )

    # Stated by the bank, not held by the platform. Named so the customer knows what the bank
    # will look at, and so nobody reads a silent pass as a check that happened.
    if product.min_age:
        out.unchecked.append(f"being {product.min_age} or over")
    for req in (product.requirements or {}).get("documents", []) or []:
        out.unchecked.append(str(req))
    # There is no income data anywhere in this platform. This is the criterion every lender
    # weighs most heavily, and saying so is the honest version of an eligibility answer.
    out.unchecked.append("affordability — your income and existing commitments")

    out.monthly = monthly_repayment(amt, product.annual_rate_pct, term or 0)
    if product.arrangement_fee_pct:
        out.fee = (amt * Decimal(str(product.arrangement_fee_pct)) / Decimal(100)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    return out


def describe(check: PreCheck) -> str:
    """The reply. Explains and estimates; never approves."""
    p = check.product
    cur = p.currency or ""
    lines: list[str] = []

    if check.blocked:
        lines.append(
            f"I can't put that one forward as it stands — {check.failed[0]}."
        )
        if len(check.failed) > 1:
            lines += [""] + [f"• {f}" for f in check.failed[1:]]
        lines.append("")
        if p.min_amount is not None and p.max_amount is not None:
            lines.append(
                f"Our **{p.name}** runs from {float(p.min_amount):,.0f} to "
                f"{float(p.max_amount):,.0f} {cur}. Tell me an amount in that range and I'll "
                f"work out what it would cost."
            )
        return "\n".join(lines)

    lines.append(f"Here's what our **{p.name}** would look like for that:")
    lines.append("")
    lines.append(f"• **Amount** {float(check.amount):,.2f} {cur}".rstrip())
    if check.term_months:
        lines.append(f"• **Term** {check.term_months} months")
    if p.annual_rate_pct is not None:
        lines.append(f"• **Rate** {float(p.annual_rate_pct):g}% a year")
    if check.monthly is not None:
        lines.append(f"• **Around {float(check.monthly):,.2f} {cur} a month**".rstrip())
        cost = total_cost(check.monthly, check.term_months or 0, check.amount)
        # A zero-rate product costs nothing to borrow; the pennies that survive rounding the
        # monthly payment are not a cost and printing "about 0.04" reads as a bug.
        if cost is not None and cost >= 1:
            lines.append(f"• Cost of borrowing over the term, about {float(cost):,.2f} {cur}".rstrip())
    else:
        lines.append("• We confirm the rate when you apply, so I can't estimate the monthly cost yet")
    if check.fee is not None:
        lines.append(f"• One-off arrangement fee {float(check.fee):,.2f} {cur}".rstrip())

    if check.passed:
        lines += ["", "What I can already see:"] + [f"• {x}" for x in check.passed]

    if check.unchecked:
        lines += [
            "",
            "What I **can't** check from here — the team will:",
        ] + [f"• {x}" for x in check.unchecked]

    lines += [
        "",
        "That's an estimate, not an offer, and it isn't a decision on whether you'll get it. "
        "Shall I put an application in for you?",
    ]
    return "\n".join(lines)


async def create_application(
    db: AsyncSession,
    *,
    bank: TenantBank,
    customer: Customer | None,
    customer_external_id: str,
    check: PreCheck,
    customer_name: str | None = None,
    session_id: str | None = None,
) -> LoanApplication:
    """Record the request. Status is `submitted` and nothing here moves it further."""
    row = LoanApplication(
        tenant_id=bank.id,
        reference_code=_reference(),
        product_id=check.product.id,
        product_key=check.product.product_key,
        product_name=check.product.name,
        customer_external_id=customer_external_id,
        customer_name=customer_name,
        amount=check.amount,
        currency=check.product.currency,
        term_months=check.term_months,
        quoted_rate_pct=check.product.annual_rate_pct,
        estimated_monthly=check.monthly,
        status=STATUS_SUBMITTED,
        session_id=session_id,
        context={
            "passed": check.passed,
            "failed": check.failed,
            "unchecked": check.unchecked,
            "quoted_at": _now().isoformat(),
        },
        created_at=_now(),
        updated_at=_now(),
    )
    db.add(row)
    await db.flush()
    return row


async def applications_for(
    db: AsyncSession, tenant_id: uuid.UUID, customer_external_id: str, limit: int = 10
) -> list[LoanApplication]:
    return list(
        (
            await db.execute(
                select(LoanApplication)
                .where(
                    LoanApplication.tenant_id == tenant_id,
                    LoanApplication.customer_external_id == customer_external_id,
                )
                .order_by(LoanApplication.created_at.desc())
                .limit(limit)
            )
        ).scalars().all()
    )
