"""
Seed realistic multi-tenant banking data with labelled fraud typologies.

Why this exists
---------------
The shipped fraud model was trained by make_synthetic() on 200 rows (160 legit /
40 fraud) with hand-drawn feature distributions. That cannot support a credible
metric claim.

build_feature_vector() derives velocity, device-sharing, reuse and travel features
by querying the transactions table, so signal has to emerge from the *structure* of
the data rather than from features written directly. This script therefore generates
plausible customer behaviour over time and injects fraud as behavioural episodes.

Design notes
------------
* Full transaction history is written, but only a subset carries a FraudOutcome
  label. That mirrors how banks actually operate (only investigated cases get
  adjudicated) and keeps supervised training cost bounded while every scored row
  still sees rich history behind it.
* Hard negatives are deliberate: legitimate foreign travel, phone upgrades and
  genuine large purchases all trip naive rules. Without them a model reaches a
  meaningless ~0.99 AUC by learning "new device => fraud".

Usage
-----
    cd backend && ./.venv/bin/python -m scripts.seed_demo_fraud_data
    SEED_RESET=1 ...   # wipe previously seeded demo rows first
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import os
import random
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import delete, select

# Seeding writes rows for several tenants in one pass, so it runs on the owner
# connection rather than the RLS-constrained API role.
from app.database import AsyncAdminSessionLocal as AsyncSessionLocal
from app.models import Customer, FraudOutcome, TenantBank, Transaction

RNG_SEED = 20260720
DAYS_HISTORY = 90
# Share of customers who experience a fraud episode in the 90-day window.
#
# This is a customer-level over-sample and is deliberately higher than any real book: far
# fewer than one in six customers is defrauded in a quarter. It is set by the number it
# controls downstream, which is the one that matters to a model — the share of *transactions*
# carrying a fraud label. Each victim contributes a couple of fraudulent payments against a
# background of well over a hundred honest ones, so 16% of customers produces roughly 0.3% of
# transactions, which is the right order of magnitude: card fraud runs about 6.5 basis points
# of transaction value, and Visa's acquirer monitoring already calls 50bps "Above Standard".
#
# The previous 0.12 produced 1.66% of transactions — five times too high — because the
# episodes were larger, not because more customers were hit. Prevalence is what calibration,
# precision and alert volume all inherit; victim count is a sampling choice, and over-sampling
# episodes is exactly what you do to assemble a training set. Both are stated rather than
# blended into one number, which is what made the old figure hard to interpret.
FRAUD_VICTIM_RATE = 0.07
# Share of legitimate transactions that get adjudicated. Banks only label what they
# investigate, so the labelled set is deliberately enriched for fraud relative to the
# live population. Standard case-control sampling; see the calibration note in README.
#
# Lowered with the victim rate to keep the labelled set at a size training can chew through
# while preserving enrichment: the population sits near 0.3% fraud and the labelled subset
# near 9%, so the model still sees enough positives to learn from. app/services/calibration.py
# carries the prior-shift that maps a probability calibrated at the labelled rate back onto
# the population rate — without it, enrichment silently inflates every downstream number.
LEGIT_LABEL_RATE = 0.030
# Adjudication is imperfect. A fraction of confirmed verdicts are wrong: chargebacks
# that were really buyer's remorse get logged as fraud, and cleverly disguised fraud
# gets waved through as legit. Injecting this label noise stops the classes from being
# perfectly separable — real fraud detection lives around AUC 0.90-0.97, and a model
# that scores 0.999 has usually memorised an artifact rather than learned fraud.
LABEL_NOISE_RATE = 0.03
# Fraction of fraud episodes that deliberately "blend in": committed on the victim's
# own device with amounts close to their normal spend (social engineering, coerced
# transfers, authorised-push-payment scams). These are the cases device/velocity
# features cannot catch, and their absence is what made device features look decisive.
FRAUD_BLEND_RATE = 0.35

# Merchant categories with a rough real-world fraud propensity used only to steer
# which merchants fraud episodes prefer. The model never sees these numbers.
CATEGORIES = {
    "groceries":     0.02,
    "fuel":          0.03,
    "restaurant":    0.03,
    "utilities":     0.01,
    "telecom":       0.02,
    "retail":        0.05,
    "transport":     0.03,
    "pharmacy":      0.01,
    "education":     0.01,
    "entertainment": 0.05,
    "atm":           0.06,
    "transfer":      0.08,
    "electronics":   0.12,
    "travel":        0.10,
    "crypto":        0.28,
    "gambling":      0.22,
}
EVERYDAY = ["groceries", "fuel", "restaurant", "utilities", "telecom",
            "transport", "pharmacy", "retail"]
CASHOUT = ["atm", "transfer", "crypto", "electronics", "gambling"]

CHANNELS = ["pos", "mobile_app", "web", "atm", "ussd"]

# Countries the feature engine has centroids for; used for travel realism.
HOME = "GH"
NEARBY = ["NG", "CI", "SN", "ZA", "KE"]          # plausible regional travel
FAR = ["GB", "US", "AE", "CN", "DE", "IN"]        # long-haul


def _h(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _api_key(env: str, name: str) -> tuple[str, str, str]:
    raw = f"sk_{env}_{_h(name)[:32]}"
    return raw, _h(raw), raw[:8]


class Profile:
    """A customer's stable behavioural fingerprint."""

    def __init__(self, rng: random.Random, tenant_id: str, idx: int):
        self.rng = rng
        self.tenant_id = tenant_id
        self.external_id = f"CUST{idx:05d}"
        self.id = str(uuid.uuid4())
        # Spending scale varies by an order of magnitude across the book.
        self.base_amount = round(rng.lognormvariate(3.6, 0.75), 2)
        self.txns_per_day = max(0.25, rng.gauss(1.4, 0.7))
        self.devices = [f"dev_{uuid.uuid4().hex[:12]}" for _ in range(rng.randint(1, 3))]
        self.ips = [_h(f"ip_{uuid.uuid4().hex[:10]}") for _ in range(rng.randint(1, 3))]
        self.home_country = HOME if rng.random() < 0.93 else rng.choice(NEARBY)
        self.city = rng.choice(["Accra", "Kumasi", "Takoradi", "Tamale", "Cape Coast"])
        self.favourites = rng.sample(EVERYDAY, k=rng.randint(3, 6))
        # Most customers are low risk; the tail matters for calibration.
        self.risk_score = round(min(0.95, max(0.01, rng.betavariate(1.6, 9.0))), 3)
        self.phone_hash = _h(f"phone_{self.external_id}_{tenant_id}")
        self.night_owl = rng.random() < 0.15

    def hour(self) -> int:
        """Diurnal rhythm: business-hours peak, small hours are rare."""
        if self.night_owl and self.rng.random() < 0.35:
            return self.rng.choice([0, 1, 2, 3, 22, 23])
        return int(min(23, max(5, self.rng.gauss(14, 4))))

    def amount(self, category: str) -> float:
        scale = {
            "utilities": 1.4, "education": 4.0, "travel": 5.0, "electronics": 3.5,
            "atm": 1.2, "transfer": 2.0, "pharmacy": 0.5, "groceries": 0.8,
        }.get(category, 1.0)
        return round(max(1.0, self.base_amount * scale * self.rng.lognormvariate(0, 0.45)), 2)


def _tx(profile: Profile, ts: datetime, category: str, amount: float, *,
        device: str, ip: str, country: str, city: str, channel: str,
        merchant_id: str, currency: str) -> Transaction:
    return Transaction(
        id=str(uuid.uuid4()),
        tenant_id=profile.tenant_id,
        customer_id=profile.id,
        external_tx_id=f"TX{uuid.uuid4().hex[:16]}",
        amount=amount,
        currency=currency,
        merchant_category=category,
        merchant_name=merchant_id.replace("_", " ").title(),
        merchant_id=merchant_id,
        location_country=country,
        location_city=city,
        device_id=device,
        ip_address_hash=ip,
        channel=channel,
        status="completed",
        tx_timestamp=ts,
        created_at=ts,
    )


def _merchant(rng: random.Random, category: str) -> str:
    return f"{category}_{rng.randint(1, 40):03d}"


def build_customer_history(
    profile: Profile, start: datetime, end: datetime, currency: str,
    rng: random.Random, shared_devices: list[str],
    household_device: str | None = None,
) -> tuple[list[Transaction], list[Transaction]]:
    """Return (legit_transactions, fraud_transactions) for one customer."""
    legit: list[Transaction] = []
    fraud: list[Transaction] = []

    device = rng.choice(profile.devices)
    # Some customers legitimately share a device with household members, so a device
    # seen across several accounts is not fraud-exclusive. Without this, the count of
    # accounts-per-device separates the classes perfectly and dominates the model.
    if household_device is not None:
        profile.devices.append(household_device)
    days = (end - start).days

    # ---- baseline legitimate activity -------------------------------------
    for day in range(days):
        date = start + timedelta(days=day)
        rate = profile.txns_per_day * (0.65 if date.weekday() >= 5 else 1.0)
        for _ in range(min(8, _poisson(rng, rate))):
            category = rng.choice(profile.favourites) if rng.random() < 0.8 \
                else rng.choice(EVERYDAY)
            ts = date.replace(hour=profile.hour(), minute=rng.randint(0, 59),
                              second=rng.randint(0, 59))
            legit.append(_tx(
                profile, ts, category, profile.amount(category),
                device=rng.choice(profile.devices) if rng.random() < 0.25 else device,
                ip=rng.choice(profile.ips), country=profile.home_country,
                city=profile.city, channel=rng.choice(CHANNELS),
                merchant_id=_merchant(rng, category), currency=currency,
            ))

    # ---- hard negative: legitimate large payments -------------------------
    # The most important negatives in the set. Without them every transaction above about a
    # thousand was fraud — 98.8% of labelled payments over 1,000 carried a fraud label — so
    # "large" was a synonym for "fraudulent" and any model trained here learned an amount
    # threshold that would be catastrophic on a real book, where the biggest payments of the
    # month are rent, fees and a new fridge. The upper tail has to be mostly honest, because
    # in life it is.
    #
    # These are deliberately unremarkable: the customer's own device, their own city, their
    # normal hours. The only thing separating them from a cash-out is the amount, which is
    # exactly the crutch being taken away.
    home_device = rng.choice(profile.devices)

    # Rent or a mortgage, monthly, on a stable day of the month. Roughly two thirds of the
    # book pays housing costs through the account.
    if rng.random() < 0.65:
        rent_day = rng.randint(1, 28)
        rent_amount = round(max(400.0, profile.base_amount * rng.uniform(12, 45)), 2)
        for day in range(days):
            date = start + timedelta(days=day)
            if date.day != rent_day:
                continue
            legit.append(_tx(
                profile, date.replace(hour=rng.randint(8, 19), minute=rng.randint(0, 59)),
                "transfer", round(rent_amount * rng.uniform(0.98, 1.02), 2),
                device=home_device, ip=rng.choice(profile.ips),
                country=profile.home_country, city=profile.city, channel="web",
                merchant_id=_merchant(rng, "transfer"), currency=currency,
            ))

    # Big-ticket purchases: an appliance, a laptop, a flight, a vet bill. Irregular by nature,
    # which is the point — a model must not treat "unusual for this customer" as sufficient.
    for _ in range(_poisson(rng, 1.6)):
        when = start + timedelta(days=rng.randint(0, max(1, days - 1)),
                                 hours=rng.randint(9, 20), minutes=rng.randint(0, 59))
        category = rng.choice(["electronics", "travel", "retail", "education"])
        legit.append(_tx(
            profile, when, category,
            round(max(300.0, profile.base_amount * rng.uniform(8, 60)), 2),
            device=home_device if rng.random() < 0.8 else rng.choice(profile.devices),
            ip=rng.choice(profile.ips), country=profile.home_country,
            city=profile.city, channel=rng.choice(["pos", "web"]),
            merchant_id=_merchant(rng, category), currency=currency,
        ))

    # School or university fees: large, once or twice a term, and a classic false positive
    # because the amount dwarfs everything else the account does.
    if rng.random() < 0.22:
        for _ in range(rng.randint(1, 2)):
            when = start + timedelta(days=rng.randint(0, max(1, days - 1)),
                                     hours=rng.randint(9, 16))
            legit.append(_tx(
                profile, when, "education",
                round(max(600.0, profile.base_amount * rng.uniform(20, 90)), 2),
                device=home_device, ip=rng.choice(profile.ips),
                country=profile.home_country, city=profile.city, channel="web",
                merchant_id=_merchant(rng, "education"), currency=currency,
            ))

    # ---- hard negative: genuine holiday abroad ----------------------------
    # Legitimate, but crosses a border and uses foreign merchants. Travel is
    # paced so speed stays under the 900 km/h impossible-travel threshold.
    if rng.random() < 0.12 and days > 20:
        dest = rng.choice(NEARBY + FAR)
        depart = start + timedelta(days=rng.randint(5, days - 12))
        # 10h gap represents the flight itself.
        cursor = depart + timedelta(hours=10)
        for _ in range(rng.randint(4, 14)):
            cursor += timedelta(hours=rng.uniform(4, 20))
            category = rng.choice(["restaurant", "retail", "travel", "transport"])
            legit.append(_tx(
                profile, cursor, category, profile.amount(category) * rng.uniform(0.8, 2.2),
                device=device, ip=rng.choice(profile.ips), country=dest,
                city="Abroad", channel=rng.choice(["pos", "web"]),
                merchant_id=_merchant(rng, category), currency=currency,
            ))

    # ---- hard negative: phone upgrade (new device, permanently adopted) ----
    if rng.random() < 0.18 and days > 20:
        new_device = f"dev_{uuid.uuid4().hex[:12]}"
        switch = start + timedelta(days=rng.randint(10, days - 5))
        profile.devices.append(new_device)
        for t in legit:
            if t.tx_timestamp >= switch:
                t.device_id = new_device

    # ---- hard negative: legitimate rapid sequences -------------------------
    # Without these, "several transactions minutes apart" identifies fraud perfectly,
    # because every fraud typology below is a burst. The model then learns burst =>
    # fraud, scores ~0.999 AUC on generated data and collapses in production. Real
    # customers burst constantly: a supermarket run split across cards, a round of
    # airtime top-ups, paying several bills in one sitting.
    for _ in range(rng.randint(2, 6)):
        burst_day = start + timedelta(days=rng.randint(0, max(1, days - 1)))
        cursor = burst_day.replace(hour=profile.hour(), minute=rng.randint(0, 50))
        kind = rng.choice([
            ["groceries", "groceries", "restaurant"],
            ["telecom", "telecom", "telecom"],
            ["utilities", "utilities", "telecom", "transport"],
            ["retail", "retail", "restaurant", "transport"],
        ])
        for category in kind[:rng.randint(2, len(kind))]:
            cursor += timedelta(minutes=rng.randint(1, 12))
            legit.append(_tx(
                profile, cursor, category, profile.amount(category) * rng.uniform(0.4, 1.3),
                device=device, ip=rng.choice(profile.ips), country=profile.home_country,
                city=profile.city, channel=rng.choice(["pos", "mobile_app", "ussd"]),
                merchant_id=_merchant(rng, category), currency=currency,
            ))

    # ---- hard negative: one genuine large purchase ------------------------
    if rng.random() < 0.25:
        category = rng.choice(["electronics", "travel", "education", "retail"])
        ts = start + timedelta(days=rng.randint(1, max(1, days - 1)),
                               hours=rng.randint(9, 19))
        legit.append(_tx(
            profile, ts, category, profile.amount(category) * rng.uniform(6, 14),
            device=device, ip=rng.choice(profile.ips), country=profile.home_country,
            city=profile.city, channel="web", merchant_id=_merchant(rng, category),
            currency=currency,
        ))

    # ---- fraud episode ----------------------------------------------------
    # Victim probability rises with the customer's PRE-EXISTING risk score, so the
    # feature carries genuine, weak signal. Crucially the score is never adjusted after
    # the fact: bumping a victim's risk because they were defrauded writes the label
    # straight into the feature, which is exactly the leak that made customer_risk_score
    # dominate the model with a 0.99+ AUC. The multiplier is deliberately gentle (most
    # fraud still strikes ordinary-risk customers), and the score stays noisy.
    victim_prob = FRAUD_VICTIM_RATE * (0.5 + 1.5 * profile.risk_score)
    if rng.random() < victim_prob:
        fraud.extend(_fraud_episode(profile, start, end, currency, rng, shared_devices))

    return legit, fraud


def _fraud_episode(profile: Profile, start: datetime, end: datetime, currency: str,
                   rng: random.Random, shared_devices: list[str]) -> list[Transaction]:
    """One of five typologies, each expressed as behaviour rather than as features."""
    days = (end - start).days
    onset = start + timedelta(days=rng.randint(3, max(4, days - 2)),
                              hours=rng.randint(0, 23))
    # "low_and_slow" exists so that inter-transaction timing cannot separate the
    # classes on its own. Patient fraud — a compromised account drained gradually to
    # stay under velocity rules — is both realistic and the case a velocity-only model
    # misses entirely, so it belongs in the training set rather than being assumed away.
    # "high_value_transfer" is the counterweight to the legitimate large payments added to
    # build_customer_history. Adding honest rent and school fees fixed a tail that was 98.8%
    # fraud, but on its own it created the mirror-image lie: no fraud at all above a thousand,
    # teaching a model that large payments are safe. Both are wrong. Real books carry
    # authorised-push-payment scams, invoice redirection and business email compromise, where
    # a single instruction moves a lot of money — so the upper tail is mostly honest, and not
    # exclusively so.
    typology = rng.choices(
        ["card_testing", "account_takeover", "impossible_travel", "cashout_burst",
         "device_farm", "low_and_slow", "blend_in", "high_value_transfer"],
        weights=[0.13, 0.16, 0.09, 0.11, 0.10, 0.14, 0.15, 0.12],
    )[0]
    out: list[Transaction] = []

    if typology == "high_value_transfer":
        # One or two large transfers to a new payee. The customer's own device and country,
        # because they authorised it themselves after being deceived — so device, geography
        # and velocity all look normal and the amount is the only surface signal. That makes
        # it the hardest case in the set, and the one where blocking on amount alone would
        # take down the honest large payments alongside it.
        cursor = onset
        for _ in range(rng.randint(1, 2)):
            out.append(_tx(
                profile, cursor, "transfer",
                round(max(900.0, profile.base_amount * rng.uniform(25, 140)), 2),
                device=rng.choice(profile.devices), ip=rng.choice(profile.ips),
                country=profile.home_country, city=profile.city, channel="web",
                merchant_id=_merchant(rng, "transfer"), currency=currency,
            ))
            cursor += timedelta(hours=rng.uniform(0.5, 30))

    elif typology == "blend_in":
        # Authorised-push-payment / social-engineering scam: the customer is tricked
        # into transacting on their OWN device, from their normal location, at amounts
        # only somewhat above their usual spend. Nothing about the device, velocity or
        # geography is anomalous — the only tells are the merchant category (cash-out)
        # and a modest amount lift. These deliberately overlap legit behaviour so that
        # device/velocity features cannot achieve perfect separation.
        cursor = onset
        for _ in range(rng.randint(2, 5)):
            cursor += timedelta(hours=rng.uniform(1, 30))
            if cursor >= end:
                break
            category = rng.choice(["transfer", "transfer", "crypto", "retail"])
            out.append(_tx(
                profile, cursor, category,
                round(profile.amount(category) * rng.uniform(1.3, 3.0), 2),
                device=rng.choice(profile.devices), ip=rng.choice(profile.ips),
                country=profile.home_country, city=profile.city,
                channel=rng.choice(["mobile_app", "web"]),
                merchant_id=_merchant(rng, category), currency=currency,
            ))
        return out

    if typology == "low_and_slow":
        # One modest withdrawal every day or two on a device the victim never used,
        # amounts deliberately close to the customer's normal spend.
        device = f"dev_{uuid.uuid4().hex[:12]}"
        ip = _h(f"ip_{uuid.uuid4().hex[:10]}")
        cursor = onset
        for _ in range(rng.randint(4, 10)):
            cursor += timedelta(hours=rng.uniform(18, 52))
            if cursor >= end:
                break
            category = rng.choice(["transfer", "atm", "retail", "telecom"])
            out.append(_tx(
                profile, cursor, category,
                round(profile.base_amount * rng.uniform(0.9, 2.2), 2),
                device=device, ip=ip, country=profile.home_country,
                city=profile.city, channel=rng.choice(["mobile_app", "web", "ussd"]),
                merchant_id=_merchant(rng, category), currency=currency,
            ))
        return out

    if typology == "card_testing":
        # Many micro-authorisations at one merchant within minutes, new device.
        device = f"dev_{uuid.uuid4().hex[:12]}"
        ip = _h(f"ip_{uuid.uuid4().hex[:10]}")
        merchant = _merchant(rng, "retail")
        cursor = onset
        for _ in range(rng.randint(8, 22)):
            cursor += timedelta(seconds=rng.randint(20, 180))
            out.append(_tx(profile, cursor, "retail", round(rng.uniform(0.5, 6.0), 2),
                           device=device, ip=ip, country=profile.home_country,
                           city=profile.city, channel="web", merchant_id=merchant,
                           currency=currency))

    elif typology == "account_takeover":
        # New device + new IP + foreign country + escalating cash-out.
        device = f"dev_{uuid.uuid4().hex[:12]}"
        ip = _h(f"ip_{uuid.uuid4().hex[:10]}")
        dest = rng.choice(FAR)
        cursor = onset
        amount = profile.base_amount * rng.uniform(3, 6)
        for _ in range(rng.randint(3, 9)):
            cursor += timedelta(minutes=rng.randint(4, 40))
            amount *= rng.uniform(1.1, 1.7)
            category = rng.choice(CASHOUT)
            out.append(_tx(profile, cursor, category, round(amount, 2),
                           device=device, ip=ip, country=dest, city="Unknown",
                           channel=rng.choice(["web", "mobile_app"]),
                           merchant_id=_merchant(rng, category), currency=currency))

    elif typology == "impossible_travel":
        # Home transaction, then another continent minutes later.
        device = f"dev_{uuid.uuid4().hex[:12]}"
        out.append(_tx(profile, onset, "groceries", profile.amount("groceries"),
                       device=rng.choice(profile.devices), ip=rng.choice(profile.ips),
                       country=profile.home_country, city=profile.city, channel="pos",
                       merchant_id=_merchant(rng, "groceries"), currency=currency))
        cursor = onset + timedelta(minutes=rng.randint(6, 45))
        for _ in range(rng.randint(2, 6)):
            category = rng.choice(CASHOUT)
            out.append(_tx(profile, cursor, category,
                           round(profile.base_amount * rng.uniform(2, 9), 2),
                           device=device, ip=_h(f"ip_{uuid.uuid4().hex[:10]}"),
                           country=rng.choice(FAR), city="Unknown", channel="web",
                           merchant_id=_merchant(rng, category), currency=currency))
            cursor += timedelta(minutes=rng.randint(5, 30))

    elif typology == "cashout_burst":
        # Rapid ATM/transfer drain on a known device (insider or coerced).
        cursor = onset
        for _ in range(rng.randint(5, 14)):
            cursor += timedelta(minutes=rng.randint(2, 18))
            category = rng.choice(["atm", "transfer"])
            out.append(_tx(profile, cursor, category,
                           round(profile.base_amount * rng.uniform(2, 5), 2),
                           device=rng.choice(profile.devices), ip=rng.choice(profile.ips),
                           country=profile.home_country, city=profile.city,
                           channel=rng.choice(["atm", "ussd"]),
                           merchant_id=_merchant(rng, category), currency=currency))

    else:  # device_farm — one device drives many victims (fraud ring)
        device = rng.choice(shared_devices)
        ip = _h(f"ring_ip_{rng.randint(1, 6)}")
        cursor = onset
        for _ in range(rng.randint(3, 8)):
            cursor += timedelta(minutes=rng.randint(10, 90))
            category = rng.choice(["crypto", "transfer", "gambling"])
            out.append(_tx(profile, cursor, category,
                           round(profile.base_amount * rng.uniform(1.5, 4.5), 2),
                           device=device, ip=ip, country=profile.home_country,
                           city=profile.city, channel="web",
                           merchant_id=_merchant(rng, category), currency=currency))

    return out


def _poisson(rng: random.Random, lam: float) -> int:
    """Knuth sampler; avoids a numpy dependency in the seeding path."""
    import math
    l, k, p = math.exp(-lam), 0, 1.0
    while True:
        k += 1
        p *= rng.random()
        if p <= l:
            return k - 1


# Raised from 700/300. At the realistic fraud rate above, a book of 1,000 customers yields a
# few hundred frauds — too few to quote a precision figure from. Prevalence and sample size
# are separate dials and were previously being traded against each other.
TENANTS = [
    {"name": "First National Bank Ghana", "country": "GH", "currency": "GHS", "customers": 3500},
    {"name": "Accra Trust Microfinance", "country": "GH", "currency": "GHS", "customers": 1500},
]


async def _purge_tenant(db, tenant_id: str) -> None:
    """Delete every row belonging to a tenant, whatever tables it has spread into.

    The old reset named four tables — outcomes, transactions, customers, the tenant — and
    fell over on the first foreign key it had not thought of (`fraud_alerts` referencing
    `transactions`). Thirty-odd tables carry a tenant_id today and more arrive with each
    feature, so a hand-maintained delete order is a list that is wrong the moment someone
    adds a migration and does not think to update this script.

    Instead the tables are read from the live schema and deleted in repeated passes: rows a
    foreign key still protects fail, get skipped, and are retried once whatever referenced
    them has gone. It converges in a handful of passes without anyone having to encode the
    dependency graph by hand, and it stays correct as the schema grows.
    """
    from sqlalchemy import text as _text

    tables = [r[0] for r in (await db.execute(_text(
        "select table_name from information_schema.columns "
        "where column_name = 'tenant_id' and table_schema = 'public' "
        "and table_name <> 'tenant_banks' order by table_name"
    ))).fetchall()]

    remaining = list(tables)
    for _ in range(len(tables) + 1):
        if not remaining:
            break
        blocked: list[str] = []
        for table in remaining:
            # Each delete gets its own savepoint: a foreign-key failure rolls back that
            # statement alone, leaving the surrounding transaction usable for the next pass.
            try:
                async with db.begin_nested():
                    await db.execute(_text(f'DELETE FROM "{table}" WHERE tenant_id = :t'),
                                     {"t": str(tenant_id)})
            except Exception:
                blocked.append(table)
        if len(blocked) == len(remaining):
            raise RuntimeError(
                "reset stalled — these tables could not be cleared and are probably in a "
                f"foreign-key cycle: {', '.join(blocked)}"
            )
        remaining = blocked


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reset", action="store_true", default=bool(os.getenv("SEED_RESET")))
    args = parser.parse_args()

    rng = random.Random(RNG_SEED)
    end = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    start = end - timedelta(days=DAYS_HISTORY)

    async with AsyncSessionLocal() as db:
        if args.reset:
            existing = (await db.execute(
                select(TenantBank.id).where(TenantBank.name.in_([t["name"] for t in TENANTS]))
            )).scalars().all()
            for tid in existing:
                await _purge_tenant(db, tid)
                await db.execute(delete(TenantBank).where(TenantBank.id == tid))
            await db.commit()
            print(f"reset: removed {len(existing)} previously seeded tenant(s)")

        summary = []
        for spec in TENANTS:
            raw, key_hash, prefix = _api_key("live", spec["name"])
            tenant = TenantBank(
                id=str(uuid.uuid4()), name=spec["name"], country_code=spec["country"],
                api_key_hash=key_hash, api_key_prefix=prefix,
                fraud_threshold=0.75, care_model="rules", tone_config={},
                is_active=True, created_at=start, updated_at=start,
            )
            db.add(tenant)
            await db.flush()

            # A small pool of devices reused across victims => fraud-ring signal.
            shared_devices = [f"dev_ring_{uuid.uuid4().hex[:10]}" for _ in range(4)]
            # Legit household devices, each shared by 2-4 ordinary customers.
            household_devices = [f"dev_home_{uuid.uuid4().hex[:10]}" for _ in range(max(3, spec["customers"] // 60))]

            n_legit = n_fraud = n_labelled = 0
            customers, txs, outcomes = [], [], []

            for idx in range(spec["customers"]):
                p = Profile(rng, tenant.id, idx)
                # ~1 in 8 customers belongs to a shared household.
                household = rng.choice(household_devices) if rng.random() < 0.13 else None
                legit, fraud = build_customer_history(
                    p, start, end, spec["currency"], rng, shared_devices,
                    household_device=household,
                )
                # NB: risk_score is intentionally NOT modified based on `fraud`. It is a
                # pre-existing prior that already influenced victim selection; adjusting
                # it here would leak the label into the feature.

                customers.append(Customer(
                    id=p.id, tenant_id=tenant.id, external_id=p.external_id,
                    phone_hash=p.phone_hash, risk_score=p.risk_score,
                    account_count=rng.randint(1, 3), is_flagged=bool(fraud and rng.random() < 0.5),
                    metadata_={"segment": rng.choice(["retail", "sme", "premium"]),
                               "home_city": p.city},
                    created_at=start, updated_at=end,
                ))

                # Verdicts are recorded days after the event, never at the instant of it.
                # created_at is what the feature layer treats as "when we knew", so
                # adjudicating instantly would let the first transaction of a fraud
                # episode mark the account as known-fraud for the rest of that same
                # episode -- the label leaking into its own features.
                for t in legit:
                    txs.append(t)
                    if rng.random() < LEGIT_LABEL_RATE:
                        # A small share of genuinely-legit activity is mislabelled fraud.
                        label = ("CONFIRMED_FRAUD" if rng.random() < LABEL_NOISE_RATE
                                 else "CONFIRMED_LEGIT")
                        outcomes.append(FraudOutcome(
                            id=str(uuid.uuid4()), tenant_id=tenant.id, transaction_id=t.id,
                            classification=label, source="seed",
                            created_at=t.tx_timestamp + timedelta(days=rng.uniform(2, 21)),
                        ))
                        n_labelled += 1
                for t in fraud:
                    txs.append(t)
                    # A small share of real fraud slips through as "legit".
                    label = ("CONFIRMED_LEGIT" if rng.random() < LABEL_NOISE_RATE
                             else "CONFIRMED_FRAUD")
                    outcomes.append(FraudOutcome(
                        id=str(uuid.uuid4()), tenant_id=tenant.id, transaction_id=t.id,
                        classification=label, source="seed",
                        created_at=t.tx_timestamp + timedelta(days=rng.uniform(3, 25)),
                    ))
                    n_labelled += 1
                n_legit += len(legit)
                n_fraud += len(fraud)

            db.add_all(customers)
            await db.flush()
            for i in range(0, len(txs), 2000):
                db.add_all(txs[i:i + 2000])
                await db.flush()
            for i in range(0, len(outcomes), 2000):
                db.add_all(outcomes[i:i + 2000])
                await db.flush()
            await db.commit()

            summary.append({
                "bank": spec["name"], "tenant_id": tenant.id, "api_key": raw,
                "customers": spec["customers"], "legit": n_legit, "fraud": n_fraud,
                "labelled": n_labelled,
            })
            print(f"seeded {spec['name']}: {n_legit + n_fraud} txns "
                  f"({n_fraud} fraud, {n_labelled} labelled)")

    print("\n" + "=" * 72)
    for s in summary:
        rate = s["fraud"] / max(1, s["legit"] + s["fraud"]) * 100
        print(f"{s['bank']}")
        print(f"  tenant_id : {s['tenant_id']}")
        print(f"  API key   : {s['api_key']}")
        print(f"  customers : {s['customers']:,}   transactions: {s['legit'] + s['fraud']:,}")
        print(f"  fraud     : {s['fraud']:,} ({rate:.2f}%)   labelled: {s['labelled']:,}")
    print("=" * 72)


if __name__ == "__main__":
    asyncio.run(main())
