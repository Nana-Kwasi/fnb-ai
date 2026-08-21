"""Merchant Category Codes — turning what the card rails send into what a customer asks for.

A customer asks "how much did I spend on fuel?". Nobody tells the bank that a payment was for
fuel: the merchant's acquiring bank assigns them a four-digit **MCC** (ISO 18245) when they are
onboarded to accept cards, and every authorisation message the card network sends the issuer
carries it. `5541` means Service Stations. The category is a fact that arrives on the rails,
not an inference and not something the customer tags.

This module is the seam for that. A bank integrating with the platform sends `mcc` on each
card transaction and the platform derives the category; a bank that has already categorised
its own feed sends `merchant_category` directly and this is bypassed. Either way the care
assistant queries one canonical field.

What this deliberately does NOT do is guess. Account-to-account transfers have no merchant and
therefore no MCC — no bank in the world can categorise them, and the honest answer for those is
"Transfer", not a guess derived from the counterparty's name.

Only the codes a retail bank actually sees are listed. An unmapped MCC returns None and the
transaction keeps whatever category the bank sent, so an unfamiliar code degrades to
uncategorised rather than to a wrong category.
"""
from __future__ import annotations

# Canonical category names. Kept lowercase and human-readable because they are shown to
# customers ("you mostly spend on: fuel, groceries") and matched against what a customer types.
FUEL = "fuel"
GROCERIES = "groceries"
RESTAURANTS = "restaurants"
TRANSPORT = "transport"
TRAVEL = "travel"
UTILITIES = "utilities"
TELECOM = "telecom"
HEALTH = "health"
EDUCATION = "education"
ENTERTAINMENT = "entertainment"
RETAIL = "retail"
ELECTRONICS = "electronics"
CLOTHING = "clothing"
INSURANCE = "insurance"
GOVERNMENT = "government"
CHARITY = "charity"
CASH = "cash"
GAMBLING = "gambling"
CRYPTO = "crypto"
PROFESSIONAL = "professional"

# MCC -> category. Ranges are expressed explicitly rather than as loops so the mapping stays
# greppable: when a customer disputes a categorisation, someone has to be able to find the
# line that produced it.
MCC_TO_CATEGORY: dict[str, str] = {
    # Fuel
    "5541": FUEL, "5542": FUEL, "5983": FUEL,
    # Groceries and food retail
    "5411": GROCERIES, "5422": GROCERIES, "5441": GROCERIES, "5451": GROCERIES,
    "5462": GROCERIES, "5499": GROCERIES,
    # Eating out
    "5812": RESTAURANTS, "5813": RESTAURANTS, "5814": RESTAURANTS,
    # Transport
    "4111": TRANSPORT, "4121": TRANSPORT, "4131": TRANSPORT, "4784": TRANSPORT,
    "7523": TRANSPORT, "5533": TRANSPORT,
    # Travel
    "3000": TRAVEL, "4511": TRAVEL, "4722": TRAVEL, "7011": TRAVEL, "3501": TRAVEL,
    # Utilities
    "4900": UTILITIES, "4931": UTILITIES,
    # Telecom
    "4812": TELECOM, "4814": TELECOM, "4815": TELECOM, "4899": TELECOM,
    # Health
    "8011": HEALTH, "8021": HEALTH, "8031": HEALTH, "8049": HEALTH, "8062": HEALTH,
    "8071": HEALTH, "5912": HEALTH,
    # Education
    "8211": EDUCATION, "8220": EDUCATION, "8241": EDUCATION, "8249": EDUCATION, "8299": EDUCATION,
    # Entertainment
    "7832": ENTERTAINMENT, "7841": ENTERTAINMENT, "7911": ENTERTAINMENT, "7922": ENTERTAINMENT,
    "7929": ENTERTAINMENT, "7991": ENTERTAINMENT, "7996": ENTERTAINMENT, "7997": ENTERTAINMENT,
    # Retail
    "5311": RETAIL, "5300": RETAIL, "5399": RETAIL, "5200": RETAIL, "5261": RETAIL,
    # Electronics
    "5732": ELECTRONICS, "5734": ELECTRONICS, "5722": ELECTRONICS, "7622": ELECTRONICS,
    # Clothing
    "5611": CLOTHING, "5621": CLOTHING, "5631": CLOTHING, "5641": CLOTHING, "5651": CLOTHING,
    "5661": CLOTHING, "5691": CLOTHING, "5699": CLOTHING,
    # Insurance
    "6300": INSURANCE, "5960": INSURANCE,
    # Government
    "9211": GOVERNMENT, "9222": GOVERNMENT, "9311": GOVERNMENT, "9399": GOVERNMENT,
    # Charity
    "8398": CHARITY, "8641": CHARITY, "8661": CHARITY,
    # Cash access — an ATM withdrawal is not "spending on" anything.
    "6010": CASH, "6011": CASH, "6012": CASH,
    # Higher-risk categories the fraud engine also cares about
    "7995": GAMBLING, "7801": GAMBLING, "7802": GAMBLING,
    "6051": CRYPTO,
    # Professional services
    "8111": PROFESSIONAL, "8931": PROFESSIONAL, "7392": PROFESSIONAL,
}

# Every category the platform recognises, for validating what a bank sends and for matching a
# customer's wording against something real.
KNOWN_CATEGORIES: frozenset[str] = frozenset(MCC_TO_CATEGORY.values()) | {"transfer"}

# What customers call these things. A person says "petrol" or "gas", never "5541", and rarely
# the exact category name. Maps a spoken word to a canonical category.
CATEGORY_SYNONYMS: dict[str, str] = {
    "petrol": FUEL, "gas": FUEL, "diesel": FUEL, "filling station": FUEL, "gas station": FUEL,
    "fuel": FUEL,
    "grocery": GROCERIES, "groceries": GROCERIES, "supermarket": GROCERIES, "food shopping": GROCERIES,
    "foodstuff": GROCERIES, "provisions": GROCERIES,
    "restaurant": RESTAURANTS, "restaurants": RESTAURANTS, "eating out": RESTAURANTS,
    "food": RESTAURANTS, "takeaway": RESTAURANTS, "dining": RESTAURANTS,
    "transport": TRANSPORT, "taxi": TRANSPORT, "uber": TRANSPORT, "bolt": TRANSPORT,
    "trotro": TRANSPORT, "bus": TRANSPORT, "fare": TRANSPORT,
    "travel": TRAVEL, "flight": TRAVEL, "flights": TRAVEL, "hotel": TRAVEL, "airline": TRAVEL,
    "utility": UTILITIES, "utilities": UTILITIES, "electricity": UTILITIES, "power": UTILITIES,
    "water": UTILITIES, "ecg": UTILITIES, "light bill": UTILITIES,
    "telecom": TELECOM, "airtime": TELECOM, "data": TELECOM, "phone": TELECOM,
    "internet": TELECOM, "mobile": TELECOM,
    "health": HEALTH, "hospital": HEALTH, "pharmacy": HEALTH, "medical": HEALTH,
    "doctor": HEALTH, "clinic": HEALTH, "drugs": HEALTH,
    "education": EDUCATION, "school": EDUCATION, "school fees": EDUCATION,
    "tuition": EDUCATION, "university": EDUCATION,
    "entertainment": ENTERTAINMENT, "netflix": ENTERTAINMENT, "cinema": ENTERTAINMENT,
    "movies": ENTERTAINMENT, "streaming": ENTERTAINMENT,
    "shopping": RETAIL, "retail": RETAIL, "store": RETAIL, "mall": RETAIL,
    "electronics": ELECTRONICS, "gadgets": ELECTRONICS, "laptop": ELECTRONICS, "phone shop": ELECTRONICS,
    "clothes": CLOTHING, "clothing": CLOTHING, "fashion": CLOTHING, "shoes": CLOTHING,
    "insurance": INSURANCE,
    "government": GOVERNMENT, "tax": GOVERNMENT, "taxes": GOVERNMENT,
    "charity": CHARITY, "donation": CHARITY, "church": CHARITY,
    "cash": CASH, "atm": CASH, "withdrawal": CASH, "withdrawals": CASH,
    "gambling": GAMBLING, "betting": GAMBLING, "bet": GAMBLING, "lottery": GAMBLING,
    "crypto": CRYPTO, "bitcoin": CRYPTO,
    "transfer": "transfer", "transfers": "transfer",
}


def category_for_mcc(mcc: str | int | None) -> str | None:
    """Canonical category for a merchant category code, or None if unmapped.

    Returning None rather than a fallback is deliberate: an unknown MCC means we do not know
    what the merchant sells, and recording a guess would put a wrong category in front of the
    customer with no way for them to tell it apart from a real one.
    """
    if mcc is None:
        return None
    code = str(mcc).strip()
    if not code:
        return None
    # Card networks pad to four digits; some feeds drop leading zeros.
    code = code.zfill(4) if code.isdigit() and len(code) < 4 else code
    return MCC_TO_CATEGORY.get(code)


def resolve_category(*, mcc: str | int | None = None, merchant_category: str | None = None) -> str | None:
    """Category for a transaction, preferring what the bank explicitly stated.

    A bank that has already categorised its feed knows its own merchants better than a generic
    code table does, so its value wins. MCC is the fallback for a raw card feed.
    """
    stated = (merchant_category or "").strip()
    if stated:
        lowered = stated.lower()
        # Normalise a recognised value; pass anything else through untouched so a bank's own
        # taxonomy is never silently discarded.
        return lowered if lowered in KNOWN_CATEGORIES else stated
    return category_for_mcc(mcc)


def canonical_category(word: str | None) -> str | None:
    """Map a word a customer typed onto a category, or None."""
    if not word:
        return None
    w = " ".join(str(word).strip().lower().split())
    if w in KNOWN_CATEGORIES:
        return w
    return CATEGORY_SYNONYMS.get(w)
