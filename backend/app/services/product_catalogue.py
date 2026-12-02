"""One product list, for the customer and for the console.

The bug this exists to stop
---------------------------
There were two product vocabularies and they disagreed. A customer who asked "what does FNB
Ghana offer" was read the bank's own published range — Everyday accounts, Home loans, Cards,
32 Day Interest Plus. An administrator opening Product advisers saw something else entirely —
Mortgage, Investments, Loan application — because that screen was built from the assistant's
*intent* ids. Nobody could tell whether "Mortgage" was one of the products the bot had just
listed or a twelfth product nobody had mentioned, and an officer assigned to "Mortgage" looked
like an officer assigned to nothing a customer had ever been shown.

Both lists were individually correct, which is what made it hard to see. The published range is
what the bank sells. The intent ids are what the assistant can recognise. They are different
kinds of thing, and the screen was presenting one as the other.

How they are reconciled
-----------------------
The bank's published range wins the naming, because it is what the customer is shown and the
only list either party can check against a brochure. The intents are then attached underneath
it: each intent carries the phrases it was trained on, so an intent belongs to the published
product whose text those phrases actually appear in. MORTGAGE lists "home loan" among its
phrases, and the bank's "Home loans" entry says "home loan" in the first line — so MORTGAGE is
how a customer reaches Home loans, and Home loans is what the officer is assigned to.

Two honest leftovers, both surfaced rather than hidden:

  * A published product no intent reaches. The assistant can list it but cannot answer about
    it, so booking an adviser for it would never trigger. Shown as not routable.
  * An intent no published product claims — WIRE_TRANSFER, ACCOUNT_CLOSURE. These are services
    rather than things in a product brochure. They stay bookable under their own name, because
    a customer asking about them is exactly as qualified a lead, and dropping them would have
    silently unstaffed products the bank had already filled in.

Nothing here is bank-specific. A bank that uploads a different product document gets a
different catalogue on the next refresh, with no code change — which is the whole point, since
the alternative is a hardcoded list that is wrong for the second tenant.
"""
from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import KnowledgeChunk

# Intents that are conversational plumbing rather than anything a bank sells. Offering to book
# an adviser for "put me through to a human" or "where is the nearest ATM" would be nonsense.
NON_PRODUCT_INTENTS = {
    "HUMAN_ESCALATION", "COMPLAINT", "CONTACT_SUPPORT", "BRANCH_ATM", "OUT_OF_SCOPE",
    "BALANCE_INQUIRY", "TRANSACTION_HISTORY", "CARD_BLOCK", "PIN_RESET", "ACCOUNT_LOCKED",
    "FRAUD_DISPUTE", "SECURITY_GUIDANCE", "ADDRESS_UPDATE", "PHONE_UPDATE", "SORT_CODE",
    "SWIFT_CODE", "IBAN", "CHEQUE_BOOK", "DIRECT_DEBIT", "TRANSFER_FEES",
}

# A phrase has to be worth matching on. "loan" appears in half the corpus and would attach
# every lending intent to every lending product; two words is where a phrase starts to name
# one thing. Single words are still used, but only as a weak tie-break.
_MIN_MULTIWORD_LEN = 2

_CACHE: dict[str, tuple[float, list["Product"]]] = {}
_CACHE_TTL_SECONDS = 120


@dataclass
class Product:
    key: str
    label: str
    #: Intent ids that route a customer here. Empty means the assistant cannot answer about
    #: this product yet, so no booking will ever be offered for it.
    intents: list[str] = field(default_factory=list)
    #: "published" — from the bank's own product document, the name customers are shown.
    #: "assistant" — a service the assistant handles that the product document does not cover.
    source: str = "published"

    @property
    def routable(self) -> bool:
        return bool(self.intents)

    def as_dict(self) -> dict:
        return {
            "key": self.key,
            "label": self.label,
            "intents": self.intents,
            "source": self.source,
            "routable": self.routable,
        }


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", str(text or "").lower()).strip("_")
    return (s[:60] or "product").upper()


def _norm(text: str) -> str:
    """Lowercase, depunctuated, space-padded — and crudely singularised.

    The padding is what makes `" home loan " in text` a word-boundary test rather than a
    substring one, so "card" cannot match inside "discard".

    The singularising is not cosmetic. It was the whole reason MORTGAGE floated free of the
    bank's own "Home loans" entry: the intent was trained on "home loan" and the heading is
    written "Home loans", so the padded phrase missed by exactly one character and the biggest
    product in the range showed up as a separate twelfth product with nobody assigned. Applied
    to both sides, so it cannot introduce a mismatch of its own.
    """
    words = re.sub(r"[^a-z0-9 ]+", " ", str(text or "").lower()).split()
    return " " + " ".join(w[:-1] if len(w) > 3 and w.endswith("s") else w for w in words) + " "


def _product_intents() -> list[tuple[str, list[str]]]:
    """(intent_id, phrases) for every intent that could plausibly be a product."""
    from app.ml.care_rules_loader import load_intent_rules

    try:
        rules, _ = load_intent_rules()
    except Exception:  # noqa: BLE001 — an unreadable sheet must not blank the admin screen
        return []
    out: list[tuple[str, list[str]]] = []
    for rule in rules:
        key = str(rule.get("id") or "").strip().upper()
        if not key or key in NON_PRODUCT_INTENTS:
            continue
        phrases = [str(p).strip().lower() for p in (rule.get("phrases") or []) if str(p).strip()]
        out.append((key, phrases))
    return out


async def _published_products(db: AsyncSession, tenant_id: uuid.UUID) -> list[tuple[str, str]]:
    """(heading, searchable text) for each product the bank has published.

    Same source and same ordering the assistant reads when a customer asks what the bank
    offers, so the console cannot list them in a different order or drop one.
    """
    rows = (
        await db.execute(
            select(KnowledgeChunk.content)
            .where(
                KnowledgeChunk.tenant_id == tenant_id,
                KnowledgeChunk.category.ilike("product"),
            )
            .order_by(KnowledgeChunk.document_name, KnowledgeChunk.chunk_index)
        )
    ).all()
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for (content,) in rows:
        text = " ".join(str(content or "").split())
        if not text:
            continue
        # Product chunks are written heading-sentence-first ("Home loans. FNB Ghana offers…"),
        # which is what the assistant lists back to the customer.
        head = text.split(".", 1)[0].strip()
        if not (3 <= len(head) <= 80) or head in seen:
            continue
        seen.add(head)
        out.append((head, text))
    return out


def _score(phrases: Iterable[str], heading: str, body: str) -> int:
    """How strongly an intent's trained phrases point at one published product."""
    h, b = _norm(heading), _norm(body)
    score = 0
    for phrase in phrases:
        p = _norm(phrase).strip()
        if not p:
            continue
        words = p.count(" ") + 1
        padded = f" {p} "
        if words >= _MIN_MULTIWORD_LEN:
            # A phrase naming the product in its own heading is the strongest signal there is.
            if padded in h:
                score += 10
            elif padded in b:
                score += 3
        elif padded in h:
            score += 2  # weak: single words are ambiguous, useful only to break a tie
    return score


async def catalogue(db: AsyncSession, tenant_id: uuid.UUID, *, refresh: bool = False) -> list[Product]:
    """The bank's bookable products: published names first, unclaimed services after."""
    ck = str(tenant_id)
    hit = _CACHE.get(ck)
    if hit and not refresh and time.monotonic() - hit[0] < _CACHE_TTL_SECONDS:
        return hit[1]

    published = await _published_products(db, tenant_id)
    intents = _product_intents()

    products = [Product(key=_slug(h), label=h, source="published") for h, _ in published]
    by_key = {p.key: p for p in products}

    claimed: set[str] = set()
    for intent_id, phrases in intents:
        scored = [
            (_score(phrases, heading, body), product.key)
            for (heading, body), product in zip(published, products)
        ]
        best = max((s for s, _ in scored), default=0)
        if best <= 0:
            continue
        # Every product the intent matches strongly, not just the best one.
        #
        # Winner-takes-all was wrong, and the bank's savings range is why. SAVINGS_PRODUCTS
        # scores 20 against "32 Day Interest Plus" and 12 against "Savings Account" — a
        # customer asking about savings plainly means either — but only the higher one got it,
        # so the bank's most ordinary product was reported as something the assistant could not
        # answer about at all. A share of the best score keeps the comparison relative, so a
        # runaway match (LOAN_APPLICATION: 10 on Personal loan, 3 on Home loans) still claims
        # only the one it is really about.
        for score, key in scored:
            if score * 2 >= best:
                by_key[key].intents.append(intent_id)
                claimed.add(intent_id)

    # Services the product document does not describe. They keep their own name rather than
    # being forced under a product they do not belong to — an officer assigned to "Wire
    # transfer" is meaningful; one filed under "Everyday accounts" is not.
    for intent_id, _ in intents:
        if intent_id in claimed:
            continue
        products.append(Product(
            key=intent_id,
            label=intent_id.replace("_", " ").capitalize(),
            intents=[intent_id],
            source="assistant",
        ))

    _CACHE[ck] = (time.monotonic(), products)
    return products


async def resolve_intents(db: AsyncSession, tenant_id: uuid.UUID, intent: str) -> list[Product]:
    """Every product a customer could have meant by asking about `intent`, best guess first.

    Usually one. Not always: one savings question reaches both "Savings Account" and "32 Day
    Interest Plus", and the bank may have staffed either. Returning the list lets the caller
    rank across all of them rather than picking a product first and finding it unstaffed.
    """
    key = str(intent or "").strip().upper()
    if not key:
        return []
    return [p for p in await catalogue(db, tenant_id) if p.key == key or key in p.intents]


async def resolve_intent(db: AsyncSession, tenant_id: uuid.UUID, intent: str) -> Product | None:
    """The single most likely product for `intent`, or None."""
    found = await resolve_intents(db, tenant_id, intent)
    return found[0] if found else None


async def label_for(db: AsyncSession, tenant_id: uuid.UUID, key: str) -> str:
    """Display name for a stored product key.

    Falls back to a de-slugged key so a directory row whose product was removed from the
    knowledge base still renders as words rather than vanishing off the screen.
    """
    k = str(key or "").strip().upper()
    for p in await catalogue(db, tenant_id):
        if p.key == k or k in p.intents:
            return p.label
    return k.replace("_", " ").capitalize()


def invalidate(tenant_id: uuid.UUID | str) -> None:
    """Drop the cache — call after a knowledge-base change alters the published range."""
    _CACHE.pop(str(tenant_id), None)
