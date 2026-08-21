"""Read live account facts from the bank's core, for the assistant to state.

Balance is the question customers ask most, and it is the one fact the platform must never
hold: it changes on every transaction, and a stale number quoted confidently is worse than
no number at all. So there is no cached balance anywhere here — the assistant reads it from
the bank's core at the moment it answers, or it says it cannot see it.

Same connector mechanism as card actions (`app/services/bank_connector.py`), so a bank
points the `accounts.balance` capability at their own endpoint and the assistant starts
answering balance questions with no code change.

The honesty rule is the whole design: `BalanceOutcome.ok` is False whenever the number could
not be read, and the caller says so plainly. Nothing in this module can produce a plausible
guess, because a guessed balance is the single most damaging thing a bank assistant could say.
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Customer, TenantBank
from app.models.action_connector import (
    CAPABILITY_ACCOUNT_BALANCE,
    CAPABILITY_ACCOUNT_LIST,
    CAPABILITY_ACCOUNT_PROFILE,
    MODE_LIVE,
)
from app.observability import get_logger
from app.services import bank_connector
from app.services.card_service import get_connector

_logger = get_logger(__name__)


@dataclass
class BalanceOutcome:
    ok: bool
    amount: float | None = None
    currency: str | None = None
    account_id: str | None = None
    # Why it could not be read. Operator-facing; never shown to the customer verbatim.
    detail: str | None = None
    # True when the tenant simply has no balance connector configured, as opposed to having
    # one that failed. Different thing to tell the customer: "not available here" versus
    # "couldn't reach your bank just now".
    not_configured: bool = False


def mask_email(value: str | None) -> str | None:
    """k***h@gmail.com — enough for the customer to recognise, not enough to harvest.

    Masked because the assistant's replies are persisted to ``chat_messages``, which support
    agents read and the care training pipeline consumes. A customer asking "what email do you
    have for me?" wants to confirm it is the right one, and a partial does that; writing the
    full address into every transcript spreads PII for no extra benefit.
    """
    if not value or "@" not in value:
        return value or None
    local, _, domain = value.partition("@")
    if len(local) <= 2:
        shown = local[:1] + "*"
    else:
        shown = f"{local[0]}{'*' * min(3, len(local) - 2)}{local[-1]}"
    return f"{shown}@{domain}"


def mask_phone(value: str | None) -> str | None:
    """+233 24 *** 7464 — last four kept, which is what people verify against."""
    if not value:
        return None
    digits = [c for c in str(value) if c.isdigit()]
    if len(digits) < 4:
        return None
    tail = "".join(digits[-4:])
    head = "".join(digits[:3]) if len(digits) > 7 else ""
    return f"{head}*** {tail}".strip() if head else f"*** {tail}"


@dataclass
class AccountProfile:
    ok: bool
    customer_name: str | None = None
    account_name: str | None = None
    account_id: str | None = None
    email: str | None = None
    phone: str | None = None
    country: str | None = None
    detail: str | None = None
    not_configured: bool = False

    @property
    def masked_email(self) -> str | None:
        return mask_email(self.email)

    @property
    def masked_phone(self) -> str | None:
        return mask_phone(self.phone)

    @property
    def first_name(self) -> str | None:
        """First name only, for greeting.

        Greeting someone by their full legal name reads like a form letter, not a person.
        Falls back to the whole string when there is only one word.
        """
        if not self.customer_name:
            return None
        parts = [p for p in str(self.customer_name).replace(",", " ").split() if p]
        if not parts:
            return None
        # Skip a leading title so "Mr Kwame Mensah" greets as Kwame, not Mr.
        titles = {"mr", "mrs", "ms", "miss", "dr", "prof", "rev", "hon"}
        if len(parts) > 1 and parts[0].lower().strip(".") in titles:
            parts = parts[1:]
        return parts[0].strip().title() or None


async def fetch_account_profile(
    db: AsyncSession,
    *,
    bank: TenantBank,
    customer: Customer,
) -> AccountProfile:
    """Read the account holder's name from the bank's core. Never raises.

    The platform stores no customer names (``Customer.name_encrypted`` exists but is never
    populated), so this is the only way to know who the assistant is talking to. Read live for
    the same reason as balance: identity is the bank's record, and a stale local copy is a
    thing to keep in sync and to protect for no benefit.
    """
    connector = await get_connector(db, bank.id, CAPABILITY_ACCOUNT_PROFILE)
    if connector is None or connector.mode != MODE_LIVE:
        return AccountProfile(ok=False, not_configured=True, detail="no live accounts.profile connector")

    idem = bank_connector.new_idempotency_key(
        tenant_id=str(bank.id),
        capability=CAPABILITY_ACCOUNT_PROFILE,
        subject=customer.external_id,
    )
    call = await bank_connector.execute(
        connector,
        {
            "customer_external_id": customer.external_id,
            "account_external_id": customer.external_id,
            "tenant_id": str(bank.id),
            "idempotency_key": idem,
        },
        idempotency_key=idem,
    )
    if not call.ok:
        _logger.warning("account_profile_unavailable", tenant_id=str(bank.id), detail=call.detail)
        return AccountProfile(ok=False, detail=call.detail or "bank call failed")

    mapping = dict(connector.response_map or {})
    body = call.body if isinstance(call.body, dict) else {}

    def _read(field: str, default_key: str) -> str | None:
        path = mapping.get(field)
        raw = bank_connector.extract_path(call.body, path) if path else body.get(default_key)
        text = str(raw).strip() if raw is not None else ""
        return text or None

    name = _read("customer_name", "customer_name")
    if not name:
        return AccountProfile(ok=False, detail="bank returned 200 but no name could be read")
    return AccountProfile(
        ok=True,
        customer_name=name,
        account_name=_read("account_name", "account_name"),
        account_id=_read("account_id", "account_id") or customer.external_id,
        email=_read("email", "email"),
        phone=_read("phone", "phone"),
        country=_read("country", "country"),
    )


def _coerce_amount(raw: object | None) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, bool):  # bool is an int subclass; never a balance
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    text = str(raw).strip().replace(",", "")
    # Tolerate a currency symbol or code glued to the number ("GHS 1,200.50", "$40").
    for token in ("GHS", "USD", "EUR", "GBP", "NGN", "$", "£", "€"):
        text = text.replace(token, "")
    text = text.strip()
    try:
        return float(text)
    except ValueError:
        return None


@dataclass
class AccountsOutcome:
    """Every account the customer holds, as the bank reports them.

    ``ok`` False means the set is unknown — not that it is empty. The distinction matters:
    "you have no accounts" is a statement about the customer's money and must never be
    produced by a failed lookup.
    """

    ok: bool
    accounts: list[dict] | None = None
    detail: str | None = None
    not_configured: bool = False

    @property
    def count(self) -> int:
        return len(self.accounts or [])


async def fetch_accounts(
    db: AsyncSession,
    *,
    bank: TenantBank,
    customer: Customer,
) -> AccountsOutcome:
    """List this customer's accounts from the bank's core. Never raises.

    The response is expected to carry a list under whatever key ``response_map["accounts"]``
    names (default ``accounts``), each entry holding an id, and optionally a name, currency
    and balance. Field names inside each entry are remapped the same way, so a bank whose
    core calls them something else configures it rather than needing code.
    """
    connector = await get_connector(db, bank.id, CAPABILITY_ACCOUNT_LIST)
    if connector is None or connector.mode != MODE_LIVE:
        return AccountsOutcome(
            ok=False,
            not_configured=True,
            detail="no live accounts.list connector configured",
        )

    idem = bank_connector.new_idempotency_key(
        tenant_id=str(bank.id),
        capability=CAPABILITY_ACCOUNT_LIST,
        subject=customer.external_id,
    )
    call = await bank_connector.execute(
        connector,
        {
            "customer_external_id": customer.external_id,
            "account_external_id": customer.external_id,
            "tenant_id": str(bank.id),
            "idempotency_key": idem,
        },
        idempotency_key=idem,
    )
    if not call.ok:
        _logger.warning(
            "account_list_unavailable",
            tenant_id=str(bank.id),
            http_status=call.http_status,
            detail=call.detail,
        )
        return AccountsOutcome(ok=False, detail=call.detail or "bank call failed")

    mapping = dict(connector.response_map or {})
    raw = (
        bank_connector.extract_path(call.body, mapping.get("accounts"))
        if mapping.get("accounts")
        else (call.body or {}).get("accounts") if isinstance(call.body, dict) else None
    )
    if not isinstance(raw, list):
        # A 200 we cannot read a list out of is a mapping bug, not a customer with no
        # accounts. Same rule as an unreadable balance: report unknown, never zero.
        _logger.error(
            "account_list_unmappable", tenant_id=str(bank.id), response_map=mapping
        )
        return AccountsOutcome(
            ok=False,
            detail="bank returned 200 but no account list could be read (check response_map)",
        )

    id_key = mapping.get("account_item_id") or "account_id"
    name_key = mapping.get("account_item_name") or "name"
    ccy_key = mapping.get("account_item_currency") or "currency"
    bal_key = mapping.get("account_item_balance") or "balance"

    accounts: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        acc_id = item.get(id_key)
        if acc_id is None:
            continue
        accounts.append(
            {
                "account_id": str(acc_id).strip(),
                "name": (str(item[name_key]).strip() if item.get(name_key) else None),
                "currency": (str(item[ccy_key]).strip() if item.get(ccy_key) else None),
                "balance": _coerce_amount(item.get(bal_key)),
            }
        )

    if not accounts:
        return AccountsOutcome(
            ok=False, detail="bank returned a list with no readable account ids"
        )
    return AccountsOutcome(ok=True, accounts=accounts)


async def fetch_balance(
    db: AsyncSession,
    *,
    bank: TenantBank,
    customer: Customer,
) -> BalanceOutcome:
    """Read this customer's balance from the bank's core. Never raises."""
    connector = await get_connector(db, bank.id, CAPABILITY_ACCOUNT_BALANCE)
    if connector is None or connector.mode != MODE_LIVE:
        return BalanceOutcome(
            ok=False,
            not_configured=True,
            detail="no live accounts.balance connector configured",
        )

    idem = bank_connector.new_idempotency_key(
        tenant_id=str(bank.id),
        capability=CAPABILITY_ACCOUNT_BALANCE,
        subject=customer.external_id,
    )
    call = await bank_connector.execute(
        connector,
        {
            "customer_external_id": customer.external_id,
            "account_external_id": customer.external_id,
            "tenant_id": str(bank.id),
            "idempotency_key": idem,
        },
        idempotency_key=idem,
    )
    if not call.ok:
        _logger.warning(
            "account_balance_unavailable",
            tenant_id=str(bank.id),
            http_status=call.http_status,
            detail=call.detail,
        )
        return BalanceOutcome(ok=False, detail=call.detail or "bank call failed")

    mapping = dict(connector.response_map or {})
    # Sensible fallbacks so a bank whose response already uses the obvious names needs no
    # mapping at all.
    amount = _coerce_amount(
        bank_connector.extract_path(call.body, mapping.get("balance"))
        if mapping.get("balance")
        else (call.body or {}).get("balance") if isinstance(call.body, dict) else None
    )
    currency = (
        bank_connector.extract_path(call.body, mapping.get("currency"))
        if mapping.get("currency")
        else (call.body or {}).get("currency") if isinstance(call.body, dict) else None
    )
    account_id = (
        bank_connector.extract_path(call.body, mapping.get("account_id"))
        if mapping.get("account_id")
        else (call.body or {}).get("account_id") if isinstance(call.body, dict) else None
    )

    if amount is None:
        # A 200 whose balance we cannot locate is a mapping bug, not a balance of zero.
        # Reporting it as unavailable is the only safe reading.
        _logger.error(
            "account_balance_unmappable",
            tenant_id=str(bank.id),
            response_map=mapping,
        )
        return BalanceOutcome(
            ok=False,
            detail="bank returned 200 but no balance could be read (check response_map)",
        )

    return BalanceOutcome(
        ok=True,
        amount=amount,
        currency=(str(currency).strip() if currency else None),
        account_id=(str(account_id).strip() if account_id else customer.external_id),
    )
