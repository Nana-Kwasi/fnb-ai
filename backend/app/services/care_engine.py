import asyncio
import contextvars
import json
import logging
import math
import os
import re
import time
import unicodedata
import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple
import difflib

from jose import jwt
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.ml.care_rules_loader import load_intent_rules
from app.config import settings
from app.services.artifact_store import fetch_artifact_uri_to_local_path
from app.models import (
    TenantBank,
    Customer,
    Transaction,
    ChatSession,
    ChatMessage,
    KnowledgeChunk,
)
from app.models.fraud_extra import FraudAlert
from app.models.care_escalation import CareEscalation
from app.services.care_escalation import (
    create_escalation,
    end_handoff,
    escalation_reply,
    find_by_reference,
    handoff_receipt,
    handoff_state,
    open_escalations_for_session,
    start_handoff,
    wants_to_leave_handoff,
)
from app.model_paths import resolve_default_care_intent_joblib_path
from app.services.care_transactions import (
    customer_spend_summary,
    customer_transaction_stats,
    tenant_spend_categories,
    fetch_customer_transaction_detail,
    list_customer_transactions,
    parse_natural_range,
    parse_time_range,
    wants_latest_only,
    STATEMENT_MAX_ROWS,
    TimeRange,
)
# Statement rendering, for the staged build that runs while the customer watches progress.
from app.services.care_pdf import (
    StatementRow,
    cache_statement,
    render_statement_pdf,
    statement_cache_key,
)
from app.services.care_actions import (
    CARE_ACTION_INTENT,
    detect_card_action,
    has_pending_action,
    maybe_card_action_reply,
)
from app.services.care_profile import build_customer_profile, format_profile_reply
from app.services import care_routing
from zoneinfo import ZoneInfo
from app.services.care_llm_router import route_message_llm

logger = logging.getLogger(__name__)


def _normalize_phrase(s: str) -> str:
    """Lower, strip punctuation, collapse spaces; drop optional 'a'/'the' so 'apply for a loan' matches 'apply for loan'."""
    if not s:
        return ""
    s = unicodedata.normalize("NFKC", (s or "").strip())
    t = "".join(c for c in s.lower().strip() if c.isalnum() or c.isspace())
    t = " ".join(t.split())
    for word in (" a ", " the "):
        t = t.replace(word, " ")
    return " ".join(t.split())


def _intent_for_suggested_action(text: str) -> str | None:
    """Map certain tappable chips back to canonical intents.

    This keeps system-suggested actions like 'Stay on channel' and 'Contact support'
    from falling into the generic 'Did you mean...' flow.
    """
    nm = _normalize_phrase(text)
    if not nm:
        return None
    if nm == "stay on channel":
        return "HUMAN_ESCALATION"
    if nm in ("contact support", "call support", "email support"):
        return "CONTACT_SUPPORT"
    if nm == "talk to agent":
        return "HUMAN_ESCALATION"
    if nm in ("view transactions", "view transactions in app"):
        return "TRANSACTION_HISTORY"
    return None


def _keyword_intent(text: str) -> str | None:
    """Very strong keyword hints for certain intents, used when rules don't hit.

    This helps with obvious cases like 'balanc' or 'balance' even when the exact phrase isn't
    in the Excel sheet yet.

    It is a hard override that bypasses the router, so the keyword has to be unambiguous.
    "balance" alone is not: it is an ordinary verb, and matching it bare answered "help me
    balance a chemical equation" with the account-balance script. The word only counts when
    it is account-scoped.
    """
    t = _normalize_phrase(text)
    if not t:
        return None
    if "balanc" in t and (
        t.strip() == "balance"
        or any(
            p in t
            for p in (
                "my balance", "my balanc", "account balance", "available balance",
                "current balance", "balance on my", "balance in my", "balance of my",
                "check balance", "balance enquiry", "balance inquiry",
                # Labels the assistant itself offers as tappable chips. A chip the assistant
                # puts in front of the customer must route back to the handler that produced
                # it — "Balance inquiry" was being answered with the old "I don't have access
                # to your balance" script, which is both wrong and comes from the bot's own
                # suggestion.
                "view balance in app", "balance check",
            )
        )
    ):
        return "BALANCE_INQUIRY"
    return None


# "Tell me about my account" questions. The assistant holds a full profile snapshot
# (see care_profile) but had no way to be asked for it, so these all used to land in the
# generic "Did you mean…" fallback — the assistant knew the answer and still said it didn't.
_PROFILE_QUESTION_PATTERNS = (
    "my profile",
    "my details",
    "my information",
    "my info",
    "my account details",
    "my account info",
    "about my account",
    "about me",
    "what do you know about me",
    "what do you know about my account",
    "who am i",
    "what info do you have on me",
    "what information do you have",
    "what data do you have on me",
    "my customer details",
    "my customer id",
    "my customer number",
    # The account number is already in the profile snapshot; it just had no way to be asked
    # for, so "what's my account number?" fell through to the generic fallback.
    "my account number",
    "what is my account number",
    "whats my account number",
    "my account id",
    "my account details",
    "how long have i been",
    "how long have i banked",
    "when did i join",
    "when did i open",
    "am i flagged",
    "am i blocked",
    "is my account flagged",
    "is my account restricted",
    "my risk",
    "my account summary",
    "summarise my account",
    "summarize my account",
    "overview of my account",
    "my cards",
    "what cards do i have",
    "which cards do i have",
    "how many cards",
    "card status",
    "status of my card",
    "is my card blocked",
    "is my card active",
)


def _wants_profile_summary(user_message: str) -> bool:
    t = _normalize_phrase(user_message)
    if not t:
        return False
    return any(p in t for p in _PROFILE_QUESTION_PATTERNS)


# "Has anything dodgy happened on my account?" — a fraud question about the customer's own
# history, which the database can answer precisely. Distinct from FRAUD_DISPUTE (raising a
# case) and from the security-guidance intents (advice about scams in general).
_FRAUD_HISTORY_PATTERNS = (
    "flagged transaction",
    "flagged transactions",
    "flagged payment",
    "flagged payments",
    "flagged anything",
    "anything flagged",
    "any fraud",
    "any fraudulent",
    "my fraud",
    "fraud on my account",
    "fraud on my card",
    "fraudulent transaction",
    "fraudulent transactions",
    "fraudulent activity",
    "suspicious activity",
    "suspicious transactions",
    "suspicious payments",
    "blocked transaction",
    "blocked transactions",
    "blocked payments",
    "declined by fraud",
    "stopped by fraud",
    "fraud alerts",
    "fraud alert",
    "fraud cases",
    "fraud check",
    "fraud checks",
    "fraud history",
    "unusual activity",
    "unusual transactions",
    "anything suspicious",
    "anything unusual",
    "was i hacked",
    "has anyone used my",
    "has someone used my",
    "unauthorised activity",
    "unauthorized activity",
)


# Words that make a message about fraud at all.
_FRAUD_WORDS = (
    "fraud",
    "fraudulent",
    "suspicious",
    "unusual",
    "flagged",
    "flag",
    "unauthorised",
    "unauthorized",
    "hacked",
    "compromised",
    "stolen",
)

# Words that make it about *this* customer rather than fraud in general.
_SELF_SCOPE_WORDS = ("my", "me", "mine", "i", "im", "my account", "our")

# Asking how to stay safe is a different question with a different (curated) answer. These
# shapes keep "how do I avoid fraud" out of the customer's own transaction list.
_GENERAL_ADVICE_SHAPES = (
    "how do i",
    "how can i",
    "how do you",
    "how to",
    "what is fraud",
    "what should i do if",
    "protect",
    "avoid",
    "prevent",
    "tips",
    "advice",
    "keep safe",
    "stay safe",
    "safety",
    "educate",
    "learn about",
)

# Reporting an inbound scam attempt ("I got a text asking for my OTP") is security
# guidance, not a request to list transactions. The channel words are the tell.
_SCAM_REPORT_WORDS = (
    "sms",
    "text",
    "texted",
    "email",
    "emailed",
    "call",
    "called",
    "caller",
    "message",
    "whatsapp",
    "link",
    "website",
    "otp",
    "pin",
    "password",
    "one time password",
    "phishing",
    "phish",
    "smishing",
)

# Things a fraud question can be *about*, so a bare "that's suspicious" doesn't trigger a
# database sweep.
_ACCOUNT_SUBJECT_WORDS = (
    "transaction",
    "transactions",
    "txn",
    "payment",
    "payments",
    "charge",
    "charges",
    "activity",
    "account",
    "card",
    "money",
    "history",
    "alert",
    "alerts",
    "case",
    "cases",
    "withdrawal",
    "transfer",
    "transfers",
)


def _wants_fraud_history(user_message: str) -> bool:
    """True for a question about fraud *on this customer's own account*.

    Signal-based rather than a phrase list, because customers do not phrase this one way:
    "any fraud on my account", "has anything been flagged", "was I hacked" and "show my
    suspicious payments" are the same question in four shapes, and a literal list matched
    none of them reliably.

    Three exclusions carry most of the weight. Asking how to *avoid* fraud is a guidance
    question; reporting a scam text is a guidance question; and a message about one specific
    payment belongs to the transaction lookup. Only an account-scoped question about what
    the bank's own screening found lands here.
    """
    t = _normalize_phrase(user_message)
    if not t:
        return False

    if any(p in t for p in _FRAUD_HISTORY_PATTERNS):
        return True

    tokens = set(t.split())
    if not any(w in t for w in _FRAUD_WORDS):
        return False
    if any(s in t for s in _GENERAL_ADVICE_SHAPES):
        return False
    if any(w in tokens for w in _SCAM_REPORT_WORDS) or any(
        w in t for w in ("one time password", "phishing")
    ):
        return False
    if not (tokens & set(_SELF_SCOPE_WORDS)):
        return False
    return any(w in tokens for w in _ACCOUNT_SUBJECT_WORDS)


# "Give me the details" about the rows the assistant has just listed. This is not a new
# question and it is not a row number, and those were the only two things the pick flow
# understood — so "I want full details on the fraud transactions" was read as a fresh fraud
# question and answered with the identical list, question and all. Twice in a row, verbatim.
_LISTED_DETAIL_SHAPES = (
    "full detail",
    "full details",
    "more detail",
    "more details",
    "all the details",
    "the details",
    "details on",
    "details for",
    "details about",
    "tell me more",
    "explain",
    "expand on",
    "break it down",
    "why was it flagged",
    "why were they flagged",
    "why was this flagged",
    "why was that flagged",
    "why did you flag",
    "why is it flagged",
    "what happened with",
)


# Pleasantries and plainly off-topic chat. A pending question must stand down for these, or the
# assistant holds the customer hostage to it: after a transaction list, "thanks, you have been
# helpful" was answered with "I didn't catch a period there", and "what do you think about the
# weather today" was read as the date range **today** and answered with an account search. Both
# are the flow refusing to let the conversation end or move.
_SMALLTALK_SHAPES = (
    "thank", "thanks", "cheers", "appreciate", "well done", "good job", "helpful",
    "hello", "hi there", "hey", "good morning", "good afternoon", "good evening",
    "how are you", "who are you", "what do you think", "fun fact", "joke",
    # NOT "news": "any news on my case?" is a real follow-up about the account, and excluding
    # it here would hand it to general chat, which is obliged to deny having any account access.
    "weather", "bye", "goodbye", "see you", "that is all",
    "thats all", "nothing else", "no thanks", "not now", "never mind", "nevermind",
)


def _is_smalltalk_or_offtopic(user_message: str) -> bool:
    """True when the message is a pleasantry or plainly not about the pending question.

    Used only to decide whether a *pending* question should stand down — never to route a reply.
    Being wrong here costs a re-ask; being absent cost the customer the ability to say thank you.
    """
    t = _normalize_phrase(user_message)
    if not t:
        return False
    return any(s in t for s in _SMALLTALK_SHAPES)


# "Block my account" — a customer trying to shut everything down, which the platform cannot do:
# there is a card-block capability and no account-block one. Detecting it matters more than most
# phrasing work here, because with no handler the message fell through to transaction analytics
# (it contains "account") and someone asking to secure their account was answered with
# "Overall, you have 278 transactions… I can also generate a PDF statement." That is the worst
# possible reply to that sentence: it ignores an emergency and offers paperwork.
_ACCOUNT_BLOCK_VERBS = ("block", "freeze", "lock", "suspend", "disable", "stop", "shut down", "shutdown")
_ACCOUNT_BLOCK_OBJECTS = ("my account", "my accounts", "the account", "my banking", "everything")


def _wants_account_block(user_message: str) -> bool:
    """True when the customer is asking to stop the whole account, not one card.

    A message that mentions a card is left alone: "block my card" is a real capability with its own
    consent flow, and this must never intercept it.
    """
    t = _normalize_phrase(user_message)
    if not t or "card" in t:
        return False
    if "close my account" in t or "close the account" in t:
        # Closing is a different request with its own policy and intent; blocking is urgent and
        # temporary, closing is neither.
        return False
    return any(v in t for v in _ACCOUNT_BLOCK_VERBS) and any(o in t for o in _ACCOUNT_BLOCK_OBJECTS)


def _wants_detail_on_listed(user_message: str) -> bool:
    """True when the customer is asking for the detail of rows already on screen.

    Only meaningful while a pick list is pending — the caller checks that. It deliberately does
    NOT try to work out *which* row: with one candidate there is nothing to disambiguate, and
    with several the honest response is to ask, which the caller does.
    """
    t = _normalize_phrase(user_message)
    if not t:
        return False
    return any(s in t for s in _LISTED_DETAIL_SHAPES)


# "Which case is still under review?" — a direct question about something the assistant itself
# just volunteered ("1 case still under review"), and it had no handler at all, so it fell to
# the LLM, which had no case data and said it didn't know which case was meant. Being unable to
# answer a question about your own previous sentence is the single worst look for an assistant.
_OPEN_CASE_SHAPES = (
    "which case",
    "which cases",
    "what case",
    "what cases",
    "which one is under review",
    "which is under review",
    "case under review",
    "cases under review",
    "case is still under review",
    "cases are still under review",
    "still under review",
    "under review",
    "open case",
    "open cases",
    "which case is being reviewed",
    "what is being reviewed",
)


def _wants_open_case_detail(user_message: str) -> bool:
    """True for "which case is under review?" and its variants."""
    t = _normalize_phrase(user_message)
    if not t:
        return False
    return any(s in t for s in _OPEN_CASE_SHAPES)


def _fuzzy_token_in_text(text_norm: str, targets: List[str], threshold: float) -> bool:
    """Return True if any token in text_norm is similar to any target."""
    tokens = [t for t in text_norm.split() if t]
    for token in tokens:
        for target in targets:
            if token == target:
                return True
            if difflib.SequenceMatcher(None, token, target).ratio() >= threshold:
                return True
    return False


def _looks_like_security_request(user_message: str) -> bool:
    t = _normalize_phrase(user_message)
    if not t:
        return False

    tokens = [tok for tok in t.split() if tok]
    has_passwordish = any(
        tok.startswith("passw")
        or tok in ("password", "passcode", "credential", "credentials", "creds")
        or difflib.SequenceMatcher(None, tok, "password").ratio() >= 0.76
        for tok in tokens
    )
    has_protective_language = any(
        k in t
        for k in (
            "protect",
            "security",
            "safe",
            "safety",
            "secure",
            "account protection",
            "account safe",
        )
    )

    # Hard keywords first (covers most real users fast even with minor typos).
    hard = (
        "otp",
        "one_time_password",
        "one-time_password",
        "verification_code",
        "2fa",
        "two_factor",
        "twofactor",
        "phish",
        "phishing",
        "smish",
        "smishing",
        "scam",
        "social_engineering",
        "impersonation",
        "credentials",
        "passcode",
        "password",
        "credential",
        "never_share",
        "suspicious_link",
        "suspicious_website",
        "malware",
        "public_wifi",
        "update_phone",
        "update_ios",
        "update_android",
        "transfer_scam",
        "beneficiary_scam",
        "wrong_transfer",
    )
    if any(h in t for h in hard):
        return True

    # Common typo case: "passwor", "passw0rd", etc.
    if has_passwordish and has_protective_language:
        return True

    # Fuzzy for common typos like "phishng", "accidnt", etc. "account" is deliberately not in
    # this list: on its own it is the most common noun in retail banking, not a security
    # signal, and having it here sent every message that merely mentioned an account —
    # "what is my account balance", "I want to close my account", "my account is locked out" —
    # to security guidance ahead of the rule loop. The genuine case ("how do I secure my
    # account") is caught by the secure+account test below, which is already written to
    # exclude the card and lockout wordings.
    if _fuzzy_token_in_text(t, ["phishing", "smishing", "otp"], threshold=0.82):
        return True

    # If user explicitly asks to secure their account, route to security guidance.
    contains_secure = _fuzzy_token_in_text(t, ["secure"], threshold=0.80)
    contains_account = _fuzzy_token_in_text(t, ["account"], threshold=0.74)
    contains_card = _fuzzy_token_in_text(t, ["card", "debit", "credit"], threshold=0.80)
    contains_unlock = _fuzzy_token_in_text(t, ["unlock", "locked", "block", "blocked"], threshold=0.80)
    if contains_secure and contains_account and not contains_card and not contains_unlock:
        return True

    return False


# Which bank the turn being handled belongs to. Set once per request and read by the event
# logger, so every call site does not have to carry the tenant down to it — the events are
# written from deep inside the rule engine, which has no bank object of its own.
_CURRENT_TENANT_ID: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "care_current_tenant_id", default=None
)

# Chips for *this* turn, set by whichever handler answered it.
#
# The suggested actions were a fixed list per intent, which is why they read as decoration
# rather than as part of the conversation: a reply that had just listed one flagged payment and
# asked "tell me the number of any one you want the full detail on" offered "What can you do",
# "Show my transactions" and "Talk to agent" — none of which answers the question it had just
# asked. When the assistant asks something, the chips should BE the answers, so the customer
# taps instead of guessing the wording the parser wants.
#
# A contextvar rather than a return value because the reply handlers are nested several deep and
# return plain `(reply, pdf)` tuples; threading a third element through every one of them would
# touch far more code than this earns. Handlers opt in by calling set_turn_actions(); a return
# site that never calls _take_turn_actions() keeps its old fixed list.
_TURN_ACTIONS: contextvars.ContextVar[List[str] | None] = contextvars.ContextVar(
    "care_turn_actions", default=None
)


def set_turn_actions(actions: Sequence[str] | None) -> None:
    """Offer these as the tappable chips for the turn being handled."""
    cleaned = [str(a).strip() for a in (actions or []) if str(a).strip()]
    _TURN_ACTIONS.set(cleaned or None)


def _take_turn_actions(default: Sequence[str]) -> List[str]:
    """The chips a handler asked for, else ``default``. Clears them so they can't leak."""
    chosen = _TURN_ACTIONS.get()
    _TURN_ACTIONS.set(None)
    return list(chosen) if chosen else [str(a) for a in default]


def _log_care_event(event: Dict[str, Any]) -> None:
    """Append a single care analytics event as JSONL.

    Kept deliberately lightweight so it can't break the main flow.

    The tenant is stamped on every event. Without it these lines were indistinguishable, and
    the health dashboard summed the whole file — so each bank was shown every other bank's
    conversation volume, intent mix and escalation rate as if it were its own.
    """
    try:
        base = Path(__file__).resolve().parents[1] / "logs"
        base.mkdir(parents=True, exist_ok=True)
        path = base / "care_events.log"
        payload = dict(event)
        payload.setdefault("ts", time.time())
        payload.setdefault("tenant_id", _CURRENT_TENANT_ID.get())
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except Exception:
        # Don't let analytics failures affect the customer flow.
        logger.debug("failed to log care event", exc_info=True)


def _extract_transaction_ref(text: str) -> str | None:
    raw = (text or "").strip()
    if not raw:
        return None
    m = re.search(
        r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-5][0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}\b",
        raw,
    )
    if m:
        return m.group(0)
    compact = raw.replace(" ", "")
    if re.fullmatch(r"[0-9a-fA-F]{32}", compact):
        try:
            return str(uuid.UUID(hex=compact))
        except ValueError:
            pass
    if re.fullmatch(r"[0-9a-fA-F\-]{36}", compact):
        try:
            return str(uuid.UUID(compact))
        except ValueError:
            pass
    m = re.search(
        r"(?:transaction|txn|transfer|payment)\s*(?:id|#|number)?\s*[:#]?\s*([A-Za-z0-9_\-]{4,128})\b",
        raw,
        flags=re.I,
    )
    if m:
        return m.group(1).strip().rstrip(".,;)")
    # A one-word message may be a bare reference the customer pasted ("cb-tr-40d399bd4a").
    # It must carry a digit to qualify: every reference this system issues does, while plain
    # words ("Hello", "thanks", "balance") do not, and treating those as an id sent greetings
    # into the transaction-detail lookup and answered them with "I couldn't find Hello".
    if (
        len(raw) <= 80
        and len(raw) >= 4
        and re.fullmatch(r"[A-Za-z0-9_\-]+", raw)
        and any(c.isdigit() for c in raw)
    ):
        return raw
    return None


def _cancel_tx_lookup_phrase(tnorm: str) -> bool:
    return tnorm in {
        "cancel",
        "never mind",
        "nevermind",
        "stop",
        "forget it",
        "no thanks",
        "no thank you",
        "dont bother",
        "don't bother",
    }


def _tx_list_or_statement_request(tnorm: str) -> bool:
    """True when user wants lists, counts, exports — not a single-tx fraud check."""
    patterns = (
        "how many",
        "list ",
        "list my",
        "show all",
        "show my",
        "show the",
        "show ",
        "recent transactions",
        "transaction history",
        "transactions this",
        "my transactions for",
        "last 10",
        "last ten",
        "last seven",
        "last 7",
        "this week",
        "this month",
        "more transactions",
        "next page",
        "pdf",
        "download",
        "generate statement",
        "bank statement",
        "my statement",
        "statement pdf",
        "e statement",
        "estatement",
    )
    if any(b in tnorm for b in patterns):
        return True
    if "count" in tnorm and ("transaction" in tnorm or "trans " in tnorm or " txn" in tnorm):
        return True
    return False


# Money-movement words that the explicit keyword gates above don't cover but that can
# still be a transaction question ("what did I spend at KFC?", "did my salary land?").
# Used only to decide whether consulting the LLM router is worth its latency.
_TX_ROUTER_HINTS = (
    "spend", "spent", "spending", "paid", "payment", "payments", "purchase", "purchases",
    "bought", "charge", "charged", "debit", "debited", "credit", "credited", "deposit",
    "withdraw", "withdrawal", "transfer", "transferred", "sent", "received", "salary",
    "refund", "merchant", "receipt", "history", "statement", "activity",
)

# Transaction actions that mean the customer is mid-flow, where a bare "more" or
# "and last month?" is a transaction follow-up rather than a new topic.
_TX_FLOW_ACTIONS = ("listed_transactions", "counted_transactions", "generated_pdf")


def _tx_router_worthwhile(
    tnorm: str,
    ctx: Dict[str, Any],
    *,
    mentions_tx: bool,
    mentions_decision: bool,
    mentions_fraud: bool,
    wants_count: bool,
    wants_list: bool,
    wants_download: bool,
    wants_more: bool,
    wants_prev: bool,
    pdf_pending: bool,
) -> bool:
    """True when the LLM router could plausibly change the transaction route.

    The router is a full 7B generation, so it must earn its latency. Two ways to qualify:
    an explicit transaction/statement signal in the message, or a short follow-up while a
    transaction flow is still open (where context, not keywords, carries the meaning).
    """
    if (
        mentions_tx
        or mentions_decision
        or mentions_fraud
        or wants_count
        or wants_list
        or wants_download
        or wants_more
        or wants_prev
        or pdf_pending
    ):
        return True
    if _tx_list_or_statement_request(tnorm):
        return True
    if any(h in tnorm for h in _TX_ROUTER_HINTS):
        return True
    # Context-carried follow-up: only for short messages, so a long new question on an
    # unrelated topic doesn't get routed just because a list was shown earlier.
    if ctx.get("last_action") in _TX_FLOW_ACTIONS and len(tnorm.split()) <= 6:
        return True
    return False


# Asking the clock. Written in post-_normalize_phrase form (no punctuation, and bare "a"/
# "the" dropped), so "What is today's date?" arrives here as "what is todays date".
_DATETIME_QUESTION_PATTERNS = (
    "todays date",
    "date today",
    "what is date",
    "whats date",
    "current date",
    "what day is it",
    "what day is today",
    "what time is it",
    "whats time",
    "current time",
    "time now",
    "date and time",
)


def _wants_current_datetime(tnorm: str) -> bool:
    """True when the customer is asking what the date or time is right now.

    An LLM has no clock: asked this, Mistral invents a date from its training data and
    states it with full confidence, which for a bank is a trust problem well beyond the
    wrong answer itself. The clock is a fact we hold, so it is answered deterministically.
    A question about *a transaction's* date is a lookup, not a clock question, so any
    transaction wording disqualifies the match and leaves it to the lookup paths.
    """
    if not tnorm:
        return False
    if any(
        k in tnorm
        for k in ("transaction", "payment", "transfer", "statement", "txn", "deposit", "withdraw", "salary")
    ):
        return False
    return any(p in tnorm for p in _DATETIME_QUESTION_PATTERNS)


def _tenant_now(bank: TenantBank) -> tuple[datetime, str]:
    """Current time in the tenant's configured timezone, defaulting as the analytics paths do."""
    tz_name = ((bank.tone_config or {}).get("timezone") or "Africa/Accra").strip()
    try:
        tz = ZoneInfo(tz_name)
    except Exception:  # noqa: BLE001 - a bad tenant config must not break the reply
        tz_name = "Africa/Accra"
        tz = ZoneInfo(tz_name)
    return datetime.now(tz), tz_name


def _current_datetime_reply(bank: TenantBank) -> str:
    now, tz_name = _tenant_now(bank)
    return (
        f"Today is {now.strftime('%A, %d %B %Y')} and the time is "
        f"{now.strftime('%H:%M')} ({tz_name}). Anything I can help you with on your account?"
    )


def _wants_transaction_detail_lookup(user_message: str) -> bool:
    """True when we should ask for a transaction ID (multi-turn) or single-shot lookup."""
    raw = unicodedata.normalize("NFKC", (user_message or "").strip()).casefold()
    tnorm = _normalize_phrase(user_message)
    if not tnorm and not raw:
        return False
    if _tx_list_or_statement_request(tnorm):
        return False
    # Raw substring: survives odd Unicode / keyboard variants the alnum-stripping step can break.
    if ("unauthor" in raw or "fraud" in raw or "scam" in raw) and any(
        w in raw for w in ("payment", "charge", "transaction", "transfer", "txn", "debit", "purchase")
    ):
        return True
    if not tnorm:
        return False
    triggers = (
        "money is gone",
        "money gone",
        "missing money",
        "money missing",
        "stolen",
        "disappeared",
        "check if",
        "is it fraud",
        "is this fraud",
        "fraud or not",
        "was it fraud",
        "verify transaction",
        "transaction fraud",
        "suspicious transaction",
        "suspicious charge",
        "unauthorised transaction",
        "unauthorized transaction",
        "wrong transaction",
        "look up transaction",
        "lookup transaction",
        "track my transaction",
        "track transaction",
        "transaction status",
        "why was my",
        "why was declined",
        "payment declined",
        "can you check",
        "investigate transaction",
        "unauthorised payment",
        "unauthorized payment",
        "someone took",
        "took money",
        "didnt authorize",
        "didn't authorize",
        "charged me",
        "unknown charge",
        "unrecognised",
        "unrecognized",
        "dont recognise",
        "don't recognise",
        "dont recognize",
        "don't recognize",
    )
    if any(x in tnorm for x in triggers):
        return True
    fraud_charge_probe = (
        any(
            k in tnorm
            for k in (
                "unauthor",
                "fraud",
                "fraudulent",
                "scam",
                "stolen",
                "hacked",
                "not me",
                "wasnt me",
                "wasn't me",
                "didnt make",
                "didn't make",
            )
        )
        and any(
            w in tnorm
            for w in (
                "payment",
                "payement",
                "charge",
                "transaction",
                "transfer",
                "money",
                "debit",
                "credit",
                "purchase",
                "withdraw",
            )
        )
    )
    if fraud_charge_probe:
        return True
    dispute_specific = "dispute" in tnorm and any(
        w in tnorm for w in ("charge", "payment", "transaction", "transfer", "fraud", "scam", "wrong")
    )
    return bool(dispute_specific)


def _message_is_bare_ref(user_message: str, ref: str | None) -> bool:
    """True when the whole message is essentially just a transaction reference.

    A customer who replies with only "cb-tr-40d399bd4a" is asking us to look that payment
    up — treat it as a lookup even though there is no "check/verify" verb. We confirm the
    ref makes up nearly the entire message so a real sentence that merely contains an id is
    left to the normal verb-paired path.
    """
    if not ref:
        return False
    residual = re.sub(re.escape(ref), "", user_message or "", flags=re.I)
    residual = re.sub(r"[^A-Za-z0-9]", "", residual)
    return len(residual) <= 3


def _is_reference_like(message: str) -> bool:
    """True when the message looks like an opaque reference code (transaction id, account
    number, reference) rather than natural language — i.e. it contains a digit-bearing
    token. Used to keep such messages OUT of the free-form general-chat path: a bare id
    must be handled by the deterministic lookup, never answered conversationally by the LLM.
    Plain words like "hello" or "thanks" contain no digits and are not blocked.
    """
    raw = message or ""
    ref = _extract_transaction_ref(raw)
    if ref and any(c.isdigit() for c in ref):
        return True
    # An id embedded in a sentence ("check cb-tr-40d399bd4a"): a hyphen-joined token that
    # contains a digit. Ordinary hyphenated words ("well-being") carry no digit and pass.
    for tok in re.findall(r"\b[A-Za-z0-9]+(?:-[A-Za-z0-9]+)+\b", raw):
        if any(c.isdigit() for c in tok):
            return True
    return False


def _ref_pairs_with_lookup_intent(tnorm: str, ref: str | None) -> bool:
    if not ref:
        return False
    hints = (
        "check",
        "verify",
        "look up",
        "lookup",
        "find",
        "track",
        "status",
        "fraud",
        "suspicious",
        "wrong",
        "investigate",
        "transaction",
        "txn",
        "payment",
        "transfer",
        "this",
        "that",
    )
    return any(h in tnorm for h in hints)


def _format_transaction_detail_for_care(detail: Dict[str, Any], bank: TenantBank) -> str:
    tz_name = ((bank.tone_config or {}).get("timezone") or "Africa/Accra").strip()
    tz = ZoneInfo(tz_name)
    ts = detail.get("timestamp")
    ts_h = "—"
    if ts:
        try:
            dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
            dt = dt.astimezone(tz)
            label = "GMT" if tz_name == "Africa/Accra" else (dt.strftime("%Z") or tz_name)
            ts_h = dt.strftime("%d %b %Y, %H:%M ") + label
        except Exception:
            ts_h = str(ts)
    amt = detail.get("amount")
    try:
        amt_s = f"{float(amt):,.2f}" if amt is not None else "—"
    except Exception:
        amt_s = str(amt)
    merchant = detail.get("merchant_name") or detail.get("merchant_category") or "—"
    lines = [
        f"Here's what I see for transaction **{detail.get('external_tx_id') or '—'}**:",
        f"• When: {ts_h}",
        f"• Amount: {amt_s} {detail.get('currency') or ''}",
        f"• Merchant / category: {merchant}",
        f"• Channel: {detail.get('channel') or '—'} · Status: {detail.get('status') or '—'}",
    ]
    if detail.get("model_decision"):
        fs = detail.get("fraud_score")
        try:
            fs_s = f"{float(fs):.3f}" if fs is not None else "n/a"
        except Exception:
            fs_s = "n/a"
        lines.append(
            f"• Fraud engine decision: **{detail['model_decision']}** (risk score {fs_s}, "
            f"confidence {detail.get('model_confidence') or '—'})."
        )
        dec = str(detail["model_decision"])
        if dec == "BLOCK":
            lines.append("  This payment was blocked or treated as high risk.")
        elif dec == "REQUEST_OTP":
            lines.append("  The system asked for extra verification (e.g. OTP) before approving.")
        elif dec in ("APPROVE", "LIMITED_APPROVAL"):
            lines.append("  The system allowed this payment (possibly with limits).")
    else:
        lines.append("• No fraud-engine score on file yet for this payment (it may still be pending).")
    if detail.get("reason_codes"):
        rc = ", ".join(str(x) for x in (detail["reason_codes"] or [])[:5])
        lines.append(f"• Signals flagged: {rc}")
    if detail.get("outcome_classification"):
        oc = detail["outcome_classification"]
        src = detail.get("outcome_source")
        lines.append(
            f"• Recorded outcome: **{oc}**" + (f" ({src})" if src else "") + "."
        )
    lines.append(
        "\nIf this doesn't match what you expect, tap **Talk to agent** and we'll connect you to a person."
    )
    return "\n".join(lines)


# How the assistant offers a date frame. Kept short and concrete: an open "which period?"
# gets answered with "recently", which is not a window. Naming a few makes the customer
# pick one, and the parser accepts far more than these (see parse_natural_range).
_RANGE_PROMPT_OPTIONS = (
    "• **today** or **yesterday**\n"
    "• **this week** or **last week**\n"
    "• **this month** or **last month**\n"
    "• a number of days — **last 14 days**\n"
    "• a specific date or span — **18 July**, or **between 2026-03-01 and 2026-03-10**\n"
    "• **everything** for your full history"
)

# The same options as tappable chips. A question written as a bulleted list of examples still
# leaves the customer typing, and typing is where the wording drifts away from what the parser
# accepts — the list above says "last 14 days" and the customer writes "past fortnight". These
# are the exact strings parse_natural_range is known to accept, so a tap always resolves.
_RANGE_PROMPT_CHIPS = (
    "Today",
    "This week",
    "This month",
    "Last 30 days",
    "Everything",
)

# A pending "which period?" question goes stale for the same reason a consent does: the
# answer stops being an answer once the conversation has moved on.
_TX_RANGE_PENDING_TTL_SECONDS = 15 * 60

_PICK_ORDINALS = {
    "first": 1, "1st": 1, "one": 1, "top": 1, "newest": 1, "latest": 1,
    "second": 2, "2nd": 2, "two": 2,
    "third": 3, "3rd": 3, "three": 3,
    "fourth": 4, "4th": 4, "four": 4,
    "fifth": 5, "5th": 5, "five": 5,
    # -1 means the final row of the list.
    "last": -1, "bottom": -1, "oldest": -1,
}


# "How much have I got?" in the shapes customers actually use. The bare word "balance" is
# already caught by _keyword_intent; these cover the ways of asking that never say it.
_BALANCE_QUESTION_PATTERNS = (
    "balance",
    "how much do i have",
    "how much have i got",
    "how much is in my account",
    "how much is left",
    "how much money do i have",
    "how much money is in",
    "whats in my account",
    "what is in my account",
    "how much can i spend",
    "available funds",
    "available balance",
    "current balance",
    "account balance",
    "my funds",
    "am i in credit",
    "how much is my account",
)


def _wants_balance(user_message: str) -> bool:
    t = _normalize_phrase(user_message)
    if not t:
        return False
    # Not a balance question if they're asking how to *find* it rather than what it is.
    if any(p in t for p in ("how do i check", "how can i check", "where do i see", "how to check")):
        return False
    # "balance" is also an ordinary English verb, so the word alone is not enough: "help me
    # balance a chemical equation" was being answered with the customer's account balance.
    #
    # The account-scoped test lives in _keyword_intent and is reused here rather than
    # duplicated. Two functions independently deciding "is this about the balance" is exactly
    # how "Balance inquiry" — a chip this assistant offers — ended up matching one and not the
    # other, and getting the stale "I don't have access to your balance" script instead of the
    # live figure. One rule, one answer.
    if "balanc" in t and _keyword_intent(user_message) != "BALANCE_INQUIRY":
        return False
    return any(p in t for p in _BALANCE_QUESTION_PATTERNS) or _keyword_intent(user_message) == "BALANCE_INQUIRY"


# "What can you actually do?" — a question about the assistant, not about banking. These were
# being keyword-matched into unrelated intents: "do you have access to my account?" contains
# "access" and "account", so it landed on ACCOUNT_LOCKED and returned the unlock-your-account
# script. A customer asking what they can delegate deserves a straight answer.
_CAPABILITY_QUESTION_PATTERNS = (
    "do you have access",
    "can you access",
    "can you see my",
    "do you see my",
    "can you view my",
    "what can you do",
    "what can you see",
    "what do you have access to",
    "what are you able to",
    "what else can you do",
    "can you help me with",
    "how can you help",
    "what can i ask you",
    "what can you help me with",
    "are you able to see",
    "do you know my",
    "can you check my",
    # Written in post-_normalize_phrase form: punctuation is stripped and bare "a"/"the" are
    # dropped, so "are you a robot?" arrives here as "are you robot". Writing the natural
    # spelling would silently never match — which is what sent "are you a robot?" to the
    # out-of-scope reply.
    "are you robot",
    "are you bot",
    "are you human",
    "are you real",
    "are you person",
    "am i talking to human",
    "am i talking to bot",
    "who are you",
    "what are you",
)


# Nouns that make "what are your …" a question about the assistant rather than about the
# bank's products. Anything else after the possessive is the bank's business, not the bot's.
_SELF_REFERRING_NOUNS = frozenset(
    {
        "capabilities",
        "abilities",
        "features",
        "functions",
        "skills",
        "limits",
        "limitations",
        "powers",
        "duties",
        "instructions",
    }
)


def _wants_capability_answer(user_message: str) -> bool:
    t = _normalize_phrase(user_message)
    if not t:
        return False
    # "can you check my balance" is a balance request, not a meta-question; likewise for a
    # named action. Those handlers own the turn and answer it by doing the thing.
    if _wants_balance(user_message) or detect_card_action(user_message) is not None:
        return False
    # The pattern "what are you" is a substring of "what are your <anything>", so every
    # question about the bank's own products matched it: "what are your overdraft charges",
    # "what are your fees", "what are your opening hours" were all answered with the
    # assistant's capability list instead of the published policy. The possessive only stays
    # a question about the assistant when what follows names the assistant itself.
    _possessive = re.match(r"what are your\s+(\w+)", t)
    if _possessive and _possessive.group(1) not in _SELF_REFERRING_NOUNS:
        return False
    return any(p in t for p in _CAPABILITY_QUESTION_PATTERNS)


async def _capability_reply(
    db: AsyncSession,
    bank: TenantBank,
    customer: Customer,
    profile: Dict[str, Any],
) -> str:
    """Say what this assistant can genuinely see and do for *this* customer, right now.

    Deliberately derived from live state rather than written as a fixed list: balance is only
    offered when that bank has a working balance connector, card actions only when the
    capability is not switched off, and transactions only when there are some. A hardcoded
    "here's what I can do" would promise things that are switched off for this tenant, which is
    exactly the sort of confident wrongness that loses a customer's trust for good.
    """
    from app.models.action_connector import (
        CAPABILITY_ACCOUNT_BALANCE,
        CAPABILITY_CARD_BLOCK,
        MODE_LIVE,
    )
    from app.services.card_service import capability_available, get_connector

    bank_name = (bank.tone_config or {}).get("bank_name") or "your bank"
    act = profile.get("activity") or {}
    cards = profile.get("cards") or []

    can_see: List[str] = ["your profile with us, and how long you've banked here"]
    can_do: List[str] = []

    bal = await get_connector(db, bank.id, CAPABILITY_ACCOUNT_BALANCE)
    if bal is not None and bal.mode == MODE_LIVE:
        can_see.append("your live account balance")

    if act.get("lifetime_transactions"):
        can_see.append(f"your transactions — {act['lifetime_transactions']} of them")
        can_do.append("pull up any period you name, and open a single payment in detail")
    else:
        can_see.append("your transaction history (there's nothing on it yet)")

    can_see.append("what our fraud checks decided on each payment, and why")
    can_do.append("show you anything the fraud engine flagged or blocked")

    if cards:
        masked = ", ".join(c["masked"] for c in cards)
        can_see.append(f"your cards — {masked}")
        if await capability_available(db, bank.id, CAPABILITY_CARD_BLOCK):
            can_do.append("block or unblock a card — I'll always ask you to confirm first")
    can_do.append("generate a PDF statement, or hand you to a human agent")

    lines = [
        f"Yes — I'm {bank_name}'s assistant and I'm signed in as you, so I can see your account. "
        "Here's exactly what that covers:",
        "",
        "**What I can see**",
    ]
    lines += [f"• {x}" for x in can_see]
    lines += ["", "**What I can do for you**"]
    lines += [f"• {x}" for x in can_do]
    lines += [
        "",
        "What I can't do: I'll never ask for your PIN, password or a one-time code, and I can't "
        "move money out of your account.",
        "",
        "So just ask me plainly — “what's my balance”, “show last month's transactions”, "
        "“has anything been flagged”, “block my card”.",
    ]
    _log_care_event(
        {"kind": "care_reply", "source": "capability_answer", "intent": "CAPABILITY_INFO"}
    )
    return "\n".join(lines)


# "Which name is on the account?" — identity questions about the account holder.
_NAME_QUESTION_PATTERNS = (
    "which name",
    "what name",
    "whats name",
    "name on my account",
    "name on account",
    "name on this account",
    "account name",
    "my name",
    "who owns this account",
    "who owns the account",
    "whose account",
    "who am i",
    "do you know my name",
    "what do you call me",
    "account holder",
)


def _wants_account_name(user_message: str) -> bool:
    t = _normalize_phrase(user_message)
    if not t:
        return False
    return any(p in t for p in _NAME_QUESTION_PATTERNS)


# "What email do you have for me?", "which number is registered?" — the details a customer
# checks when something isn't arriving, or before they update them.
_CONTACT_FIELD_PATTERNS: Dict[str, tuple[str, ...]] = {
    "email": ("my email", "email address", "email do you have", "email on my account",
              "email on file", "registered email", "which email", "what email"),
    "phone": ("my phone", "my number", "phone number", "mobile number", "registered number",
              "registered phone", "number on my account", "number on file", "which number",
              "what number", "contact number", "my mobile"),
    "country": ("my country", "which country", "what country", "country on my account",
                "country of residence"),
}

_CONTACT_ALL_PATTERNS = (
    "my contact details", "my contact info", "my details on file", "contact details",
    "my registered details", "my personal details", "details do you have",
)


def _wants_contact_details(user_message: str) -> list[str]:
    """Which contact fields were asked for, or [] for none."""
    t = _normalize_phrase(user_message)
    if not t:
        return []
    if any(p in t for p in _CONTACT_ALL_PATTERNS):
        return ["email", "phone", "country"]
    return [f for f, pats in _CONTACT_FIELD_PATTERNS.items() if any(p in t for p in pats)]


async def _contact_details_reply(
    db: AsyncSession,
    bank: TenantBank,
    customer: Customer,
    session: ChatSession,
    fields: list[str],
) -> str:
    """Report the customer's registered contact details, partially masked.

    Masked on purpose. These replies are written to ``chat_messages``, which support agents
    read and the care training pipeline consumes, so putting a full phone number and email
    into every transcript spreads personal data well beyond the conversation that needed it.
    A partial is enough for the customer to confirm the details are right — which is why
    people ask — and the full value is one tap away on the Profile screen.
    """
    profile = await _cached_account_profile(db, bank, customer, session)
    if profile is None or not profile.ok:
        return (
            "I can't see your registered contact details from here — those come from your "
            "bank's customer records and aren't connected to me yet.\n\n"
            "You'll find them on the Profile screen, and an agent can update them for you."
        )

    available = {
        "email": profile.masked_email,
        "phone": profile.masked_phone,
        "country": profile.country,
    }
    labels = {"email": "Email", "phone": "Phone", "country": "Country"}
    # Wording for the "we don't have this" case, where the label alone reads wrong
    # ("I don't have phone on file").
    absent_labels = {"email": "an email address", "phone": "a phone number", "country": "a country"}
    lines: List[str] = []
    missing: List[str] = []
    for f in fields:
        value = available.get(f)
        if value:
            lines.append(f"• {labels[f]}: {value}")
        else:
            missing.append(absent_labels[f])

    if not lines:
        what = " or ".join(missing) if missing else "those details"
        return (
            f"I don't have {what} on file for your account.\n\n"
            "You can add it on the Profile screen, or an agent can do it for you — worth "
            "doing, because that's how we reach you about anything urgent."
        )

    out = ["Here's what we have on file for you:", *lines]
    if missing:
        out.append(
            f"\nI don't have {' or '.join(missing)} recorded — you can add it on the Profile screen."
        )
    out.append(
        "\nI've shortened these for safety; the full details are on your Profile screen. "
        "If anything looks wrong, an agent can correct it."
    )
    _log_care_event({"kind": "care_reply", "source": "contact_details", "fields": fields})
    return "\n".join(out)


async def _account_name_reply(
    db: AsyncSession,
    bank: TenantBank,
    customer: Customer,
    session: ChatSession,
) -> str:
    """Say whose account this is, read live from the bank's core."""
    profile = await _cached_account_profile(db, bank, customer, session)
    if profile is not None and profile.ok and profile.customer_name:
        line = f"The account is in the name of **{profile.customer_name}**."
        if profile.account_name and profile.account_name.strip().lower() != profile.customer_name.strip().lower():
            line += f" It's listed as “{profile.account_name}”."
        return (
            line
            + f"\n\nThat's account {profile.account_id or customer.external_id}. "
            "Anything else you'd like me to check?"
        )
    return (
        "I can't see the name on your account from here — that comes from your bank's "
        "customer records and it isn't connected to me yet.\n\n"
        "You'll find it on the Profile screen. If the name looks wrong, an agent can correct it."
    )


async def _cached_account_profile(
    db: AsyncSession,
    bank: TenantBank,
    customer: Customer,
    session: ChatSession,
):
    """The account holder's details, fetched once per chat session.

    A person's name does not change during a conversation, so calling the bank on every turn
    would add a network round trip to each message for a value that cannot have moved. The
    result — including a failure — is cached on the session so a bank that is down is not
    retried on every keystroke either.
    """
    from app.services.account_service import AccountProfile, fetch_account_profile

    ctx = dict(session.metadata_ or {})
    cached = ctx.get("account_profile")
    if isinstance(cached, dict):
        return AccountProfile(**cached)

    profile = await fetch_account_profile(db, bank=bank, customer=customer)
    ctx["account_profile"] = {
        "ok": profile.ok,
        "customer_name": profile.customer_name,
        "account_name": profile.account_name,
        "account_id": profile.account_id,
        "email": profile.email,
        "phone": profile.phone,
        "country": profile.country,
        "detail": profile.detail,
        "not_configured": profile.not_configured,
    }
    session.metadata_ = ctx
    await db.flush()
    return profile


def _personalise_first_reply(reply: str, first_name: str | None, is_first_turn: bool) -> str:
    """Greet the customer by name on the opening reply of a conversation.

    Only the first turn: a person who says your name in every sentence sounds like a script,
    not a person. Rewrites an existing generic greeting rather than stacking a second one on
    top, so "Hi! How can I help?" becomes "Hi Kay! How can I help?" instead of "Hi Kay — Hi!".
    """
    if not first_name or not is_first_turn or not reply:
        return reply
    stripped = reply.lstrip()
    for opener in ("Hi there!", "Hi there", "Hello there!", "Hello!", "Hi!", "Hello", "Hi"):
        if stripped.startswith(opener):
            rest = stripped[len(opener):].lstrip(" ,!—-")
            return f"Hi {first_name}! {rest}".strip()
    if not stripped:
        return f"Hi {first_name} — {stripped}"
    # Lower-casing the first letter makes the sentence run on from the greeting — except when that
    # letter is the pronoun "I", which is capitalised wherever it appears. "Hi Kay — i can escalate
    # this" reads as a typo from the bank, and it showed up on the escalation offer, one of the few
    # replies that opens with "I".
    # Contractions count too — I'm, I'll, I've, I'd all open replies here.
    first_word = stripped.split(" ", 1)[0].rstrip(",.!?")
    is_pronoun = first_word == "I" or first_word.startswith(("I'", "I’"))
    joined = stripped if is_pronoun else stripped[0].lower() + stripped[1:]
    return f"Hi {first_name} — {joined}"


async def _balance_reply(
    db: AsyncSession,
    bank: TenantBank,
    customer: Customer,
    profile: Dict[str, Any],
) -> str:
    """Answer a balance question with the real number from the bank's core.

    Previously this intent returned a curated "you can see your balance in the app" script,
    which is the least useful possible answer: the customer is already in the app, talking to
    the bank's assistant, and asking. The number is one call away.

    The balance is read live and never cached — see account_service for why. When it cannot be
    read the assistant says so and offers a route, because the alternative is stating a figure
    it is not sure of, and a wrong balance is worse than no balance.
    """
    from app.services.account_service import fetch_balance

    outcome = await fetch_balance(db, bank=bank, customer=customer)
    if outcome.ok and outcome.amount is not None:
        currency = outcome.currency or ((profile.get("activity") or {}).get("currencies") or [""])[0]
        amount = f"{outcome.amount:,.2f}"
        line = f"Your balance is {amount} {currency}".strip() + "."
        if outcome.account_id:
            line += f" That's on account {outcome.account_id}."
        _log_care_event(
            {"kind": "care_reply", "source": "balance_live", "intent": "BALANCE_INQUIRY"}
        )
        return (
            line
            + "\n\nThat's live from your account right now. Want me to pull your recent "
            "transactions, or show anything our fraud checks flagged?"
        )

    if outcome.not_configured:
        # No connector for this bank yet. Say what is true — the assistant cannot see it —
        # rather than implying the customer is at fault for asking.
        return (
            "I can't see your live balance from this chat yet — that comes straight from your "
            "bank's account system and it isn't connected to me here.\n\n"
            "You'll find it on the Accounts screen. I can still pull your transactions for any "
            "period, show anything our fraud checks flagged, or block a card if you need."
        )

    return (
        "I couldn't reach your bank's account system just now, so I'd rather not quote you a "
        "figure I'm not sure of.\n\n"
        "Your balance is on the Accounts screen, or try me again in a moment. Anything else I "
        "can help with in the meantime?"
    )


# "How many accounts do I have?" — about the set of accounts, not the money in one of them.
# Kept distinct from the balance patterns because both mention "account": "how many accounts
# do I have" was falling through to general chat, which correctly refuses to state account
# facts, so the customer got "I can guide you on how to do that" for a question the bank's
# own core can answer exactly.
_ACCOUNT_LIST_QUESTION_PATTERNS = (
    "how many accounts",
    "how many account",
    "number of accounts",
    "list my accounts",
    "list of my accounts",
    "what accounts do i have",
    "which accounts do i have",
    "what accounts have i",
    "show my accounts",
    "show me my accounts",
    "my accounts",
    "all my accounts",
    "do i have another account",
    "do i have other accounts",
    "do i have more than one account",
    "any other accounts",
    "accounts do i hold",
)


def _wants_account_overview(user_message: str) -> bool:
    t = _normalize_phrase(user_message)
    if not t:
        return False
    # A balance question wins: "what's the balance on my accounts" wants the number, and the
    # balance handler already states which account it is on.
    if _wants_balance(user_message):
        return False
    return any(p in t for p in _ACCOUNT_LIST_QUESTION_PATTERNS)


async def _account_overview_reply(
    db: AsyncSession,
    bank: TenantBank,
    customer: Customer,
) -> str:
    """How many accounts the customer holds, read live from the bank's core.

    Same honesty rule as the balance handler: the platform keys a customer by one account id,
    so it must never count its own key and report "you have 1 account". That answer is right
    for a single-account customer and confidently wrong for anyone with a second account — the
    exact failure this connector exists to prevent. Without a live `accounts.list` connector
    the assistant says it cannot see the full picture rather than inferring one.
    """
    from app.services.account_service import fetch_accounts

    outcome = await fetch_accounts(db, bank=bank, customer=customer)

    if outcome.ok and outcome.accounts:
        n = outcome.count
        head = (
            "You have one account with us."
            if n == 1
            else f"You have {n} accounts with us."
        )
        lines = [head, ""]
        for a in outcome.accounts:
            bits = [f"• {a['account_id']}"]
            if a.get("name"):
                bits.append(f"— {a['name']}")
            if a.get("balance") is not None:
                bits.append(f"— {a['balance']:,.2f} {a.get('currency') or ''}".rstrip())
            lines.append(" ".join(bits))
        lines += ["", "That's live from your bank right now. Want the transactions on any of "
                      "them, or a statement?"]
        _log_care_event(
            {"kind": "care_reply", "source": "accounts_live", "intent": "ACCOUNT_OVERVIEW"}
        )
        return "\n".join(lines)

    if outcome.not_configured:
        return (
            "I can't see the full list of your accounts from this chat yet — that comes "
            "straight from your bank's account system and it isn't connected to me here.\n\n"
            "You'll find them on the Accounts screen. I can still pull transactions, show "
            "anything our fraud checks flagged, or block a card if you need."
        )

    return (
        "I couldn't reach your bank's account system just now, so I'd rather not tell you how "
        "many accounts you hold when I'm not sure.\n\n"
        "They're on the Accounts screen, or try me again in a moment."
    )


# "How much did I spend…" — a money total, not a transaction list.
_SPEND_QUESTION_PATTERNS = (
    "how much did i spend",
    "how much have i spent",
    "how much did i pay",
    "how much have i paid",
    "how much did i use",
    "how much money did i spend",
    "how much money have i spent",
    "what did i spend",
    "what have i spent",
    "total spend",
    "total spending",
    "my spending",
    "how much went out",
    "how much did i send",
    "sum of my",
    "total of my transactions",
)


def _wants_spend_total(user_message: str) -> bool:
    t = _normalize_phrase(user_message)
    if not t:
        return False
    return any(p in t for p in _SPEND_QUESTION_PATTERNS)


async def _extract_category_and_merchant(
    db: AsyncSession,
    bank: TenantBank,
    customer: Customer,
    user_message: str,
) -> tuple[str | None, str | None]:
    """Pull a spending category and/or a merchant name out of the customer's wording.

    Categories are matched against what this bank's data ACTUALLY contains, not a fixed list,
    so the assistant can never offer to break down spending by a category the customer has no
    transactions in — and a bank with its own taxonomy works with no code change.

    The merchant fallback is deliberately narrow. Any leftover capitalised or unknown token
    would make a plausible merchant name, and guessing one turns "how much did I spend on
    rubbish" into a confident "you spent 0.00 at RUBBISH". Only a token that actually appears
    in this customer's merchant data is accepted.
    """
    from app.services.mcc import canonical_category

    t = _normalize_phrase(user_message)
    if not t:
        return None, None
    tokens = t.split()

    available = set(await tenant_spend_categories(db, bank))
    # Longest phrases first, so "gas station" beats "gas".
    for size in (3, 2, 1):
        for i in range(len(tokens) - size + 1):
            phrase = " ".join(tokens[i : i + size])
            mapped = canonical_category(phrase)
            if mapped and mapped in available:
                return mapped, None
            if phrase in available:
                return phrase, None

    # No category. Try a merchant, verified against real data before it is used.
    stop = care_routing.STOP_TOKENS | {"spend", "spent", "paid", "pay", "transaction",
                                       "transactions", "total", "much", "money", "week",
                                       "month", "today", "yesterday", "year", "days"}
    for tok in tokens:
        if len(tok) < 3 or tok in stop or tok.isdigit():
            continue
        hits = await list_customer_transactions(
            db=db, bank=bank, customer=customer,
            time_range=parse_time_range(time_range_key="all"),
            limit=1, merchant_query=tok,
        )
        if hits:
            return None, tok
    return None, None


async def _spend_reply(
    db: AsyncSession,
    bank: TenantBank,
    customer: Customer,
    user_message: str,
) -> tuple[str, str | None]:
    """Answer "how much did I spend…" with an actual total from the ledger.

    This used to return the curated transaction-history script — a customer asking for a
    number got told where to find a list. The sum is one query.
    """
    tz_name = ((bank.tone_config or {}).get("timezone") or "Africa/Accra").strip()
    parsed = parse_natural_range(user_message, tz_name=tz_name)
    if parsed is not None:
        time_range, label, range_key = parsed.range, parsed.label, parsed.key
    else:
        # No period named. "This month" is what people mean by "how much have I spent" far
        # more often than "ever", and it is the safer default because it cannot silently
        # present a lifetime figure as a monthly one.
        time_range = parse_time_range(time_range_key="this_month", tz_name=tz_name)
        label, range_key = "this month", "this_month"

    category, merchant = await _extract_category_and_merchant(db, bank, customer, user_message)
    summary = await customer_spend_summary(
        db=db, bank=bank, customer=customer, time_range=time_range,
        category=category, merchant_query=merchant,
    )

    what = ""
    if category:
        what = f" on {category}"
    elif merchant:
        what = f" at {merchant.upper()}"

    # "this week" reads correctly bare, but a named period does not — "you spent X on groceries
    # June 2026" needs the preposition. Named periods are the ones carrying a year or a date.
    when = label if label.startswith(("this ", "last ", "the last", "today", "yesterday")) else f"in {label}"

    if not summary["count"]:
        return (
            f"I don't see any spending{what} {when}."
            + ("\n\nTry a different period, or ask me to list your transactions." if not what
               else "\n\nWant me to check a different period, or another category?"),
            None,
        )

    cur = summary["currency"] or ""
    total = f"{summary['total']:,.2f}"
    lines = [
        f"You spent **{total} {cur}**{what} {when} — across {summary['count']} "
        f"transaction{'s' if summary['count'] != 1 else ''}."
    ]
    if summary["mixed_currency"]:
        # Never add different currencies together and present one number as the truth.
        parts = ", ".join(f"{s:,.2f} {c} ({n})" for c, n, s in summary["currencies"])
        lines = [
            f"Your spending{what} {when} was across more than one currency, so here it is "
            f"separately: {parts}."
        ]
    elif summary["by_category"] and not category and not merchant:
        top = [f"{c} {s:,.2f}" for c, _n, s in summary["by_category"][:4] if s > 0]
        if top:
            lines.append("\nWhere it went: " + " · ".join(top))

    lines.append("\nWant the transactions behind that, or a different period?")
    _log_care_event(
        {"kind": "care_reply", "source": "spend_total", "range": range_key,
         "category": category, "merchant": merchant, "count": summary["count"]}
    )
    return "\n".join(lines), None


# "Show all MTN transactions", "find my electricity payments" — a filtered listing rather than
# a total. Kept separate from the spend handler because the customer wants rows, not a number.
_MERCHANT_LIST_PATTERNS = (
    "show all", "show my", "list my", "list all", "find my", "find all",
    "show me all", "transactions at", "transactions from", "payments to",
    "payments at", "payment to", "my payments",
)


async def _maybe_merchant_search_reply(
    db: AsyncSession,
    bank: TenantBank,
    customer: Customer,
    session: ChatSession,
    user_message: str,
) -> tuple[str, str | None] | None:
    """List a customer's transactions for one merchant or category.

    Only fires when a category or merchant is actually recognised in this bank's data, so a
    generic "show my transactions" still goes to the normal listing path.
    """
    t = _normalize_phrase(user_message)
    if not t or not any(p in t for p in _MERCHANT_LIST_PATTERNS):
        return None
    category, merchant = await _extract_category_and_merchant(db, bank, customer, user_message)
    if not category and not merchant:
        return None

    tz_name = ((bank.tone_config or {}).get("timezone") or "Africa/Accra").strip()
    parsed = parse_natural_range(user_message, tz_name=tz_name)
    time_range = parsed.range if parsed else parse_time_range(time_range_key="all", tz_name=tz_name)
    label = parsed.label if parsed else "your full history"

    txs = await list_customer_transactions(
        db=db, bank=bank, customer=customer, time_range=time_range, limit=10,
        category=category, merchant_query=merchant,
    )
    what = f"on {category}" if category else f"at {merchant.upper()}"
    if not txs:
        return f"I couldn't find any transactions {what} for {label}.", None

    summary = await customer_spend_summary(
        db=db, bank=bank, customer=customer, time_range=time_range,
        category=category, merchant_query=merchant,
    )
    refs = [str(x.get("transaction_id")) for x in txs if x.get("transaction_id")]
    ctx = dict(session.metadata_ or {})
    ctx.update({
        "tx_pick_pending": {"refs": refs, "purpose": "detail", "range": (parsed.key if parsed else "all"),
                            "asked_at": datetime.now(timezone.utc).isoformat()},
        "last_action": "listed_transactions",
        "pdf_offer_pending": False,
    })
    session.metadata_ = ctx
    await db.flush()

    cur = summary["currency"] or ""
    head = (
        f"You have {summary['count']} transaction{'s' if summary['count'] != 1 else ''} {what} "
        f"for {label}, totalling **{summary['total']:,.2f} {cur}**."
    )
    more = f"\n\nShowing the {len(txs)} most recent:" if summary["count"] > len(txs) else "\n"
    return (
        head + more + "\n" + _format_tx_list_for_pick(txs, bank)
        + "\n\nTell me the number of any one for the full detail.",
        None,
    )


def _mentions_single_transaction(message: str) -> bool:
    """True when the customer named one payment, singular, not a list of them."""
    t = _normalize_phrase(message)
    if not t:
        return False
    if re.search(r"\b(transactions|payments|charges|transfers|withdrawals)\b", t):
        return False
    return bool(re.search(r"\b(transaction|payment|charge|transfer|withdrawal|purchase|txn)\b", t))


# Longest statement period the assistant will produce itself. Anything longer is referred to
# a branch or support.
#
# 366 days matches what banks typically self-serve; a branch is reserved for archived periods
# beyond that, and for stamped or certified copies.
#
# Raising this to 12 months required lifting the statement row cap with it. The PDF builder
# previously read at most 200 transactions, so a year-long statement on an active account
# would have looked complete while silently omitting rows — see STATEMENT_MAX_ROWS in
# care_transactions.py. The two limits belong together: never widen the period without
# checking the row ceiling can still hold it.
#
# To change it, set this one constant; the refusal message and the period prompt both read
# the limit from here.
STATEMENT_MAX_DAYS = 366

# Statement requests, in the shapes customers use. "statement" alone is enough — there is no
# other banking meaning for the word here.
_STATEMENT_PATTERNS = (
    "statement",
    "print my transactions",
    "printout",
    "print out",
    "bank record",
    "account record",
    "proof of transactions",
    "transaction report",
)


def _wants_statement(user_message: str) -> bool:
    t = _normalize_phrase(user_message)
    if not t:
        return False
    return any(p in t for p in _STATEMENT_PATTERNS)


def _statement_pdf_url(bank: TenantBank, customer: Customer, range_key: str) -> str:
    """Short-lived signed link to the statement PDF for ``range_key``.

    The range travels inside the signed token rather than as a query parameter, so a customer
    cannot widen their own statement window by editing the URL.
    """
    now = int(datetime.now(timezone.utc).timestamp())
    token = jwt.encode(
        {
            "iss": "bankai",
            "aud": "bankai-care-pdf",
            "tenant_id": str(bank.id),
            "customer_external_id": customer.external_id,
            "range": str(range_key),
            "iat": now,
            "exp": now + 60 * 5,
        },
        settings.care_jwt_secret,
        algorithm="HS256",
    )
    return "/api/v1/care/statement.pdf?token=" + token


def _statement_period_days(parsed: Any) -> float | None:
    """Length of the period the customer ASKED for, in days; None when open-ended.

    Reads the requested duration off the range key rather than measuring the resolved window,
    because ``parse_time_range`` silently clamps a ``last_{n}d`` key to 365 days. Measuring the
    window therefore reported 365 for a two-year request, the limit check passed, and the
    customer would have received a one-year PDF captioned "the last 2 years". Refusing on the
    figure they actually asked for is the only honest reading.
    """
    if parsed is None:
        return None
    m = re.fullmatch(r"last_(\d+)d", str(parsed.key or "").strip())
    if m:
        return float(m.group(1))
    start, end = parsed.range.start, parsed.range.end
    if start is None:
        return None  # unbounded history
    return ((end or datetime.now(timezone.utc)) - start).total_seconds() / 86400.0


def _statement_too_long_reply(bank: TenantBank, label: str) -> str:
    """Refuse a long statement, and say where to get it instead."""
    tone = bank.tone_config or {}
    contact = ""
    if tone.get("support_phone"):
        contact = f" You can also call us on {tone['support_phone']}."
    elif tone.get("support_email"):
        contact = f" You can also email us at {tone['support_email']}."
    months = STATEMENT_MAX_DAYS // 30
    window = f"{STATEMENT_MAX_DAYS} days" + (f" (about {months} months)" if months >= 2 else "")
    return (
        f"I can only put together statements covering up to {window}, and {label} is longer "
        "than that.\n\n"
        "For a longer period — or if you need a stamped or certified copy for a visa, a loan "
        "or a landlord — any of our branches can print it for you, and they can go further "
        f"back than I can.{contact}\n\n"
        f"If a shorter period works, tell me which and I'll generate it now — for example "
        "**last month**, **last 30 days**, or **this week**."
    )


def _is_new_request(user_message: str) -> bool:
    """True when the message asks for something else entirely, not an answer to our question.

    A pending question ("which period?") must not swallow a new request. Because the period
    handler accepts short replies, "Can you print my statement" — five words, no date — was
    read as a failed attempt to name a period and answered with "I didn't catch a period
    there", twice in a row. The customer asked for a statement and was told off for not
    giving a date they were never asked for.

    So before treating a message as an answer, check whether it names a capability of its own.
    If it does, the pending question is abandoned and the message is routed normally: a person
    asked something new mid-conversation would drop their own question too.
    """
    if not (user_message or "").strip():
        return False
    tnorm = _normalize_phrase(user_message)

    # A message that names a period IS the answer to the pending question, and must never be
    # read as a new request — checked first, before anything else. Without this the router
    # below claims "last week" for TRANSACTION_HISTORY (its phrases contain "transactions last
    # week"), which broke the very flow this function was added to protect.
    if parse_natural_range(user_message) is not None or wants_latest_only(user_message):
        return False

    if detect_card_action(user_message) is not None:
        return True
    if _wants_balance(user_message):
        return True
    if _wants_capability_answer(user_message):
        return True
    if _wants_profile_summary(user_message):
        return True
    if _tx_list_or_statement_request(tnorm):
        return True
    # A confident hit on any configured banking intent counts too — the router only answers
    # on strong, corroborated evidence (see care_routing), so this cannot fire on a bare
    # period reply like "last week".
    return _route_intent(user_message).outcome == care_routing.ANSWER


def _pending_is_fresh(payload: Any, ttl_seconds: int) -> bool:
    if not isinstance(payload, dict):
        return False
    try:
        asked = datetime.fromisoformat(str(payload.get("asked_at")))
    except (TypeError, ValueError):
        return False
    if asked.tzinfo is None:
        asked = asked.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - asked) <= timedelta(seconds=ttl_seconds)


def _extract_pick(message: str, count: int) -> int | None:
    """Which row of an offered list the customer chose, 1-based, or None.

    Accepts "2", "number 3", "the second one", "the last one". Deliberately matches the
    *whole* message rather than searching inside it: an unanchored search for the ordinal
    "last" fires on "any suspicious transactions last month?", which opened row ten of the
    previous list instead of running the search the customer asked for. Anything that is not
    unambiguously a row number returns None, and the caller re-reads the message as a new
    request.
    """
    t = _normalize_phrase(message)
    if not t or count <= 0:
        return None
    m = re.fullmatch(r"(?:number|no|num|item|option|row)?\s*(\d{1,2})", t)
    if m:
        idx = int(m.group(1))
        return idx if 1 <= idx <= count else None
    ordinals = "|".join(_PICK_ORDINALS)
    m = re.fullmatch(rf"(?:open|show|see|view|check|details? (?:of|for))?\s*({ordinals})(?:\s+one)?", t)
    if m:
        idx = _PICK_ORDINALS[m.group(1)]
        resolved = count if idx == -1 else idx
        return resolved if 1 <= resolved <= count else None
    return None


def _format_tx_list_for_pick(txs: List[Dict[str, Any]], bank: TenantBank) -> str:
    """Numbered list, so the next turn can be "the second one" instead of a pasted id."""
    tz_name = ((bank.tone_config or {}).get("timezone") or "Africa/Accra").strip()
    tz = ZoneInfo(tz_name)
    lines: List[str] = []
    for i, x in enumerate(txs, start=1):
        ts = x.get("timestamp")
        when = "—"
        if ts:
            try:
                dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00")).astimezone(tz)
                when = dt.strftime("%d %b %Y, %H:%M")
            except (ValueError, TypeError):
                when = str(ts)
        try:
            amt = f"{float(x.get('amount') or 0):,.2f}"
        except (TypeError, ValueError):
            amt = str(x.get("amount"))
        where = x.get("merchant") or x.get("merchant_category") or x.get("channel") or "—"
        decision = x.get("model_decision")
        flag = ""
        if decision == "BLOCK":
            flag = " · ⚠️ blocked by fraud checks"
        elif decision == "REQUEST_OTP":
            flag = " · ⚠️ held for OTP"
        lines.append(
            f"{i}. {when} · {amt} {x.get('currency') or ''} · {where}{flag}\n"
            f"   Transaction ID: {x.get('transaction_id') or '—'}"
        )
    return "\n".join(lines)


async def _maybe_tx_range_flow_reply(
    db: AsyncSession,
    bank: TenantBank,
    customer: Customer,
    session: ChatSession,
    user_message: str,
) -> tuple[str, str | None] | None:
    """Pull a transaction without making the customer produce an ID first.

    The old flow had one way in: the assistant asked for a transaction ID and refused to
    move until it got one. Customers who wanted "the payment I made last Tuesday" — which
    is most of them — had to go and find an ID in another screen first, and a customer who
    could not find it simply got stuck.

    This runs the flow the other way round. The assistant asks the one question the
    customer can actually answer — *when* — then lists what it finds, numbered, and lets
    them pick a row. An ID pasted at any point is still honoured as a shortcut, and
    "my latest transaction" skips the question entirely, because that names the row.

    Returns ``(reply, pdf_url)`` when this owns the turn, else ``None``.
    """
    tnorm = _normalize_phrase(user_message)
    ctx = dict(session.metadata_ or {})
    tz_name = ((bank.tone_config or {}).get("timezone") or "Africa/Accra").strip()

    range_pending = ctx.get("tx_range_pending")
    pick_pending = ctx.get("tx_pick_pending")

    def _clear(*keys: str) -> Dict[str, Any]:
        out = dict(ctx)
        for k in keys:
            out.pop(k, None)
        return out

    # ---- The customer is choosing a row from a list we just showed --------------------
    if _pending_is_fresh(pick_pending, _TX_RANGE_PENDING_TTL_SECONDS):
        refs: List[str] = list(pick_pending.get("refs") or [])
        # "Full details on the fraud transactions" is a follow-up about the rows already on
        # screen, and it must be tested BEFORE the fraud-history bail-out below: it mentions
        # fraud, so that check claimed it as a brand-new question and replied with the very
        # same list and the very same "tell me the number" — the customer asks for detail and
        # is handed back the menu they were reading.
        if _wants_detail_on_listed(user_message):
            if len(refs) == 1:
                # Nothing to disambiguate. Asking "which number?" about a single row is the
                # behaviour that prompted this whole fix.
                detail = await fetch_customer_transaction_detail(
                    db=db, bank=bank, customer=customer, ref=refs[0]
                )
                session.metadata_ = _clear("tx_pick_pending")
                await db.flush()
                if detail:
                    _log_care_event(
                        {"kind": "care_reply", "source": "tx_pick_detail_only_row",
                         "intent": "TRANSACTION_DETAIL_LOOKUP", "ref": refs[0]}
                    )
                    set_turn_actions(
                        ["I don't recognise it", "Block my card", "Talk to fraud team"]
                    )
                    return _format_transaction_detail_for_care(detail, bank), None
                return "That payment isn't on your account any more — let me connect you to an agent.", None
            # Several rows: ask which, and offer them as chips so the customer taps a row
            # instead of guessing the wording. The pick stays pending — we are still waiting
            # on the same answer, so clearing it here would lose the list.
            set_turn_actions(
                [f"{i + 1}" for i in range(min(len(refs), 5))] + ["All of them"]
            )
            return (
                f"Happy to — which one? Reply with its number, 1 to {len(refs)}, and I'll show "
                "you the full detail including why it was flagged.",
                None,
            )
        # A new account-scoped fraud question is a new question, not a row choice. Hand it to
        # the fraud handler, which reports the counts and confirmed outcomes as well as rows.
        if _wants_fraud_history(user_message) or _is_new_request(user_message):
            session.metadata_ = _clear("tx_pick_pending")
            await db.flush()
            return None
        if _cancel_tx_lookup_phrase(tnorm):
            session.metadata_ = _clear("tx_pick_pending")
            await db.flush()
            return "Okay — cancelled. Tell me if you need anything else.", None
        idx = _extract_pick(user_message, len(refs))
        if idx is not None:
            detail = await fetch_customer_transaction_detail(
                db=db, bank=bank, customer=customer, ref=refs[idx - 1]
            )
            session.metadata_ = _clear("tx_pick_pending")
            await db.flush()
            if detail:
                _log_care_event(
                    {
                        "kind": "care_reply",
                        "source": "tx_range_pick",
                        "intent": "TRANSACTION_DETAIL_LOOKUP",
                        "user_message": user_message,
                        "ref": refs[idx - 1],
                    }
                )
                # What a customer actually does next after reading why a payment was flagged.
                set_turn_actions(["I don't recognise it", "Block my card", "Talk to fraud team"])
                return _format_transaction_detail_for_care(detail, bank), None
            return "That payment isn't on your account any more — let me connect you to an agent.", None
        # Not a row choice. A new period is a legitimate "actually, look here instead", so
        # re-run the search rather than treating it as a failed pick — but only when the message
        # really is one. parse_natural_range finds "today" inside "what do you think about the
        # weather today", and that ran an account search in answer to a remark about the weather.
        # A period answer is short; a sentence with a date word in it is a new subject.
        _looks_like_period_answer = (
            len(tnorm.split()) <= 6 and not _is_smalltalk_or_offtopic(user_message)
        )
        if not _looks_like_period_answer or (
            parse_natural_range(user_message, tz_name=tz_name) is None
            and not wants_latest_only(user_message)
        ):
            session.metadata_ = _clear("tx_pick_pending")
            await db.flush()
            return None
        ctx = _clear("tx_pick_pending")
        range_pending = {"purpose": pick_pending.get("purpose") or "detail", "asked_at": datetime.now(timezone.utc).isoformat()}

    # ---- The customer is answering "which period?" ------------------------------------
    if _pending_is_fresh(range_pending, _TX_RANGE_PENDING_TTL_SECONDS):
        purpose = str(range_pending.get("purpose") or "detail")
        if _cancel_tx_lookup_phrase(tnorm):
            session.metadata_ = _clear("tx_range_pending", "tx_pick_pending")
            await db.flush()
            return "No problem — cancelled. Ask me any time and I'll pull it up.", None

        # They asked for something else. Drop our question rather than answering theirs with
        # "I didn't catch a period there" — see _is_new_request.
        if _is_new_request(user_message):
            session.metadata_ = _clear("tx_range_pending")
            await db.flush()
            return None

        # A pasted ID short-circuits the whole flow; the detail handler downstream owns it.
        ref = _extract_transaction_ref(user_message)
        if ref and _message_is_bare_ref(user_message, ref):
            session.metadata_ = _clear("tx_range_pending")
            await db.flush()
            return None

        latest_only = wants_latest_only(user_message)
        parsed = parse_natural_range(user_message, tz_name=tz_name)
        if parsed is None and not latest_only:
            # A pleasantry or an off-topic remark is not a failed attempt at a date. Drop the
            # question so the turn is answered on its merits — "thanks, you have been helpful"
            # is five words, so the length rule below let it through to "I didn't catch a period
            # there", which is the assistant refusing to accept a thank you.
            if _is_smalltalk_or_offtopic(user_message):
                session.metadata_ = _clear("tx_range_pending")
                await db.flush()
                return None
            # Only badger a short reply. A long message is a new question, and holding the
            # customer hostage to an unanswered "which period?" is how a bot gets abandoned.
            if len(tnorm.split()) > 6:
                session.metadata_ = _clear("tx_range_pending")
                await db.flush()
                return None
            set_turn_actions(_RANGE_PROMPT_CHIPS)
            return (
                "I didn't catch a period there. You can say:\n"
                + _RANGE_PROMPT_OPTIONS
                + "\n\nOr paste the transaction ID if you have it, or say **cancel**.",
                None,
            )
        return await _run_tx_range_search(
            db, bank, customer, session, ctx, purpose=purpose, parsed=parsed, latest_only=latest_only
        )

    # ---- A fresh request that names a period on the spot ------------------------------
    # "show me the payment I made on 18 July" needs no clarifying question — the customer
    # already answered it. Only reached for messages that are asking about a payment.
    #
    # Account-scoped fraud questions are handed on: _fraud_history_reply answers those with
    # the fraud counts and confirmed outcomes as well as the rows, which is strictly more
    # than this function can say.
    if _wants_fraud_history(user_message):
        return None

    if _extract_transaction_ref(user_message):
        return None

    latest_only = wants_latest_only(user_message)
    parsed = parse_natural_range(user_message, tz_name=tz_name)

    if _wants_transaction_detail_lookup(user_message) and (latest_only or parsed is not None):
        return await _run_tx_range_search(
            db, bank, customer, session, ctx, purpose="detail", parsed=parsed, latest_only=latest_only
        )

    # "my last transaction", "what was my most recent payment" — a singular request for the
    # newest row. The analytics path used to answer this with ten rows headed "recent",
    # which is not what was asked: the customer wanted one transaction and had to work out
    # which of ten was it. Requires a singular subject so "my latest transactions" (plural)
    # still gets the list.
    if latest_only and _mentions_single_transaction(user_message):
        return await _run_tx_range_search(
            db, bank, customer, session, ctx, purpose="detail", parsed=None, latest_only=True
        )

    return None


async def _maybe_statement_reply(
    db: AsyncSession,
    bank: TenantBank,
    customer: Customer,
    session: ChatSession,
    user_message: str,
) -> tuple[str, str | None] | None:
    """Produce a PDF statement, asking for the period first when one wasn't given.

    Previously "can you print my statement" got the curated "you can view transactions in the
    app" text — an answer that tells a customer to go and do it themselves while the assistant
    has a working PDF endpoint one call away.

    Periods longer than STATEMENT_MAX_DAYS are referred to a branch rather than truncated; see
    that constant for why there is a limit at all.
    """
    if not _wants_statement(user_message):
        return None

    tz_name = ((bank.tone_config or {}).get("timezone") or "Africa/Accra").strip()
    parsed = parse_natural_range(user_message, tz_name=tz_name)
    ctx = dict(session.metadata_ or {})

    if parsed is None:
        # Ask which period, and reuse the existing pending machinery so the answer lands back
        # in _run_tx_range_search with purpose="statement".
        ctx["tx_range_pending"] = {
            "purpose": "statement",
            "asked_at": datetime.now(timezone.utc).isoformat(),
        }
        ctx["pdf_offer_pending"] = False
        session.metadata_ = ctx
        await db.flush()
        months = STATEMENT_MAX_DAYS // 30
        return (
            "Happy to. Which period should the statement cover?\n\n"
            "• **today** or **yesterday**\n"
            "• **this week** or **last week**\n"
            "• **this month** or **last month**\n"
            "• a number of days — **last 30 days**\n"
            "• a specific span — **between 2026-03-01 and 2026-03-10**\n\n"
            f"I can cover up to {STATEMENT_MAX_DAYS} days"
            + (f" (about {months} months)" if months >= 2 else "")
            + " — for anything longer, or a stamped copy, a branch can print it for you.",
            None,
        )

    return await _emit_statement(db, bank, customer, session, ctx, parsed)


async def _emit_statement(
    db: AsyncSession,
    bank: TenantBank,
    customer: Customer,
    session: ChatSession,
    ctx: Dict[str, Any],
    parsed: Any,
) -> tuple[str, str | None]:
    """Generate the statement link for an already-parsed period, or refuse if too long."""
    new_ctx = dict(ctx)
    new_ctx.pop("tx_range_pending", None)
    days = _statement_period_days(parsed)

    if days is None or days > STATEMENT_MAX_DAYS:
        session.metadata_ = new_ctx
        await db.flush()
        _log_care_event(
            {"kind": "care_reply", "source": "statement_too_long", "range": parsed.key}
        )
        return _statement_too_long_reply(bank, parsed.label), None

    # Say plainly when the statement is empty rather than handing over a blank PDF.
    txs = await list_customer_transactions(
        db=db, bank=bank, customer=customer, time_range=parsed.range, limit=200
    )
    new_ctx.update({"last_range": parsed.key, "pdf_range": parsed.key, "pdf_offer_pending": False})
    session.metadata_ = new_ctx
    await db.flush()

    if not txs:
        return (
            f"There's no activity on your account for {parsed.label}, so a statement for that "
            "period would come out blank.\n\nTell me a different period and I'll generate it — "
            "or say **everything** and I'll tell you what I can cover.",
            None,
        )

    url = _statement_pdf_url(bank, customer, parsed.key)
    _log_care_event(
        {"kind": "care_reply", "source": "statement_generated", "range": parsed.key, "rows": len(txs)}
    )
    note = (
        "\n\nIt covers the 200 most recent transactions in that period."
        if len(txs) >= 200
        else ""
    )
    return (
        f"Your statement for {parsed.label} is ready — {len(txs)} "
        f"transaction{'s' if len(txs) != 1 else ''}. Tap **Download PDF statement** below."
        + note
        + "\n\nThe link is valid for a few minutes. Ask me again any time for another period.",
        url,
    )


async def _run_tx_range_search(
    db: AsyncSession,
    bank: TenantBank,
    customer: Customer,
    session: ChatSession,
    ctx: Dict[str, Any],
    *,
    purpose: str,
    parsed: Any,
    latest_only: bool,
) -> tuple[str, str | None]:
    """List what falls in the chosen window and set up the row pick."""
    tz_name = ((bank.tone_config or {}).get("timezone") or "Africa/Accra").strip()

    # The customer was answering "which period should the statement cover?" — hand straight to
    # the statement builder rather than listing transactions.
    if purpose == "statement":
        if parsed is None:
            # "my latest transaction" is not a statement period; ask again rather than guess.
            return (
                "I need a period for the statement — for example **this week**, "
                "**last month**, or **last 30 days**.",
                None,
            )
        return await _emit_statement(db, bank, customer, session, ctx, parsed)

    fraud_only = purpose == "fraud"

    if latest_only and parsed is None:
        time_range = parse_time_range(time_range_key="all", tz_name=tz_name)
        limit, label, range_key = 3, "your most recent activity", "all"
    else:
        time_range = parsed.range
        limit, label, range_key = 10, parsed.label, parsed.key

    txs = await list_customer_transactions(
        db=db,
        bank=bank,
        customer=customer,
        time_range=time_range,
        limit=limit,
        decision_in=["BLOCK", "REQUEST_OTP"] if fraud_only else None,
    )

    new_ctx = dict(ctx)
    new_ctx.pop("tx_range_pending", None)
    new_ctx.pop("tx_id_lookup_pending", None)

    if not txs and fraud_only:
        # Nothing flagged in the window they named. Don't stop there — a customer who thinks
        # something is wrong is not reassured by "our system says it's fine", and the fraud
        # engine only flags what it caught. Show what actually went through in that period so
        # they can point at the one that worries them. This is what a person at the counter
        # would do, and it turns a dead end into the next useful turn.
        all_txs = await list_customer_transactions(
            db=db, bank=bank, customer=customer, time_range=time_range, limit=10
        )
        new_ctx["last_range"] = range_key
        if all_txs:
            refs = [str(x.get("transaction_id")) for x in all_txs if x.get("transaction_id")]
            new_ctx.update(
                {
                    "tx_pick_pending": {
                        "refs": refs,
                        "purpose": "detail",
                        "range": range_key,
                        "asked_at": datetime.now(timezone.utc).isoformat(),
                    },
                    "last_action": "listed_transactions",
                    "last_filter": None,
                    "last_limit": 10,
                    "last_offset": 0,
                    "pdf_range": range_key,
                    "pdf_offer_pending": False,
                }
            )
            session.metadata_ = new_ctx
            await db.flush()
            return (
                f"I checked {label} and our fraud engine didn't flag or block anything — so "
                f"nothing was stopped as suspicious.\n\nHere is everything that did go through "
                f"in that period, though, in case one of these is what's worrying you:\n\n"
                + _format_tx_list_for_pick(all_txs, bank)
                + "\n\nIf you don't recognise one, tell me its number and I'll show you exactly "
                "what we know about it — or I can block your card right now and get our fraud "
                "team onto it.",
                None,
            )
        # Genuinely no activity at all in that window.
        new_ctx["tx_range_pending"] = {
            "purpose": "fraud",
            "asked_at": datetime.now(timezone.utc).isoformat(),
        }
        session.metadata_ = new_ctx
        await db.flush()
        return (
            f"I checked {label} and there's no activity at all on your account in that period — "
            "nothing went through, and nothing was flagged.\n\nIf the payment you're thinking of "
            "was at a different time, tell me when and I'll look there. I can also block your "
            "card straight away if you'd rather be safe.",
            None,
        )

    if not txs:
        new_ctx["last_range"] = range_key
        # Keep the door open for another period, and remember that a bare period reply is the
        # answer to this question rather than a new topic.
        new_ctx["tx_range_pending"] = {
            "purpose": purpose,
            "asked_at": datetime.now(timezone.utc).isoformat(),
        }
        session.metadata_ = new_ctx
        await db.flush()
        # The reply asks for another period, so the chips have to be periods. Offering
        # "Download PDF statement" under a question about dates is how the suggestions came to
        # look like decoration rather than part of the conversation.
        set_turn_actions(_RANGE_PROMPT_CHIPS)
        return (
            f"I don't see any transactions on your account for {label}."
            "\n\nWant me to look at a different period? Just tell me when — for example "
            "**last month**, **between 2026-03-01 and 2026-03-10**, or **everything**.",
            None,
        )

    # Exactly one hit, and they asked for a specific payment: skip the pick and answer.
    if len(txs) == 1 and not fraud_only:
        detail = await fetch_customer_transaction_detail(
            db=db, bank=bank, customer=customer, ref=str(txs[0].get("transaction_id"))
        )
        new_ctx["last_range"] = range_key
        session.metadata_ = new_ctx
        await db.flush()
        if detail:
            return (
                f"Here's the only transaction I have for {label}:\n\n"
                + _format_transaction_detail_for_care(detail, bank),
                None,
            )

    refs = [str(x.get("transaction_id")) for x in txs if x.get("transaction_id")]
    new_ctx.update(
        {
            "tx_pick_pending": {
                "refs": refs,
                "purpose": purpose,
                "range": range_key,
                "asked_at": datetime.now(timezone.utc).isoformat(),
            },
            "last_action": "listed_transactions",
            "last_range": range_key,
            "last_filter": ["BLOCK", "REQUEST_OTP"] if fraud_only else None,
            "last_limit": limit,
            "last_offset": 0,
            "pdf_range": range_key,
            # The pick question is the live one; a following "yes" must not be read as
            # accepting a statement offer that was never made on this turn.
            "pdf_offer_pending": False,
        }
    )
    session.metadata_ = new_ctx
    await db.flush()

    heading = (
        f"These are the transactions our fraud engine flagged for {label}:"
        if fraud_only
        else f"Here's what I have for {label}:"
    )
    _log_care_event(
        {
            "kind": "care_tx_range_listed",
            "purpose": purpose,
            "range": range_key,
            "count": len(txs),
        }
    )
    return (
        heading
        + "\n\n"
        + _format_tx_list_for_pick(txs, bank)
        + "\n\nTell me the number of the one you want me to open (for example **2**), or say "
        "**statement** if you'd rather have a PDF of this period.",
        None,
    )


async def _fraud_history_reply(
    db: AsyncSession,
    bank: TenantBank,
    customer: Customer,
    session: ChatSession,
    user_message: str,
    profile: Dict[str, Any],
) -> tuple[str, str | None]:
    """Answer "has anything on my account been flagged?" from the fraud tables.

    The bank already screens every transaction and stores the decision, the reason codes
    and the confirmed outcome. The assistant used to answer this from a canned paragraph
    about how seriously the bank takes fraud, which is the one thing the customer is not
    asking. This reads the actual rows.

    Two things stay deliberate here: the customer is told the *decision* (blocked, held for
    OTP) and never the model score — a score invites argument and means nothing to them —
    and a clean account gets an explicit "nothing flagged" rather than silence, because
    "no news" is the answer they came for.
    """
    tz_name = ((bank.tone_config or {}).get("timezone") or "Africa/Accra").strip()
    fraud = profile.get("fraud") or {}

    parsed = parse_natural_range(user_message, tz_name=tz_name)
    if parsed is not None:
        time_range, label, range_key = parsed.range, parsed.label, parsed.key
    else:
        # No period named: the honest default for a fraud question is the whole history.
        # A customer asking "has anything ever been flagged" must not be shown a
        # seven-day window and told everything is fine.
        time_range = parse_time_range(time_range_key="all", tz_name=tz_name)
        label, range_key = "your full history", "all"

    txs = await list_customer_transactions(
        db=db,
        bank=bank,
        customer=customer,
        time_range=time_range,
        limit=10,
        decision_in=["BLOCK", "REQUEST_OTP"],
    )

    ctx = dict(session.metadata_ or {})
    ctx["last_range"] = range_key

    if not txs:
        # The reply below asks "when did it happen?", so the next turn has to be understood as
        # the answer to that question. Without this, a customer replying "last week" was met
        # with a canned "you can view transactions in the app" — the assistant asking a
        # question and then not listening to the answer, which is exactly what makes a bot
        # feel like a bot. Purpose is "fraud" so the follow-up re-runs the fraud search, not a
        # general listing.
        ctx["tx_range_pending"] = {
            "purpose": "fraud",
            "asked_at": datetime.now(timezone.utc).isoformat(),
        }
        ctx["pdf_offer_pending"] = False
        session.metadata_ = ctx
        await db.flush()
        clean = (
            f"Good news — looking at {label}, our fraud engine hasn't flagged or blocked any of "
            f"your transactions."
        )
        if fraud.get("scored_transactions"):
            clean += f" It screened {fraud['scored_transactions']} of your payments and let them all through."
        if fraud.get("open_alerts"):
            clean += (
                f"\n\nThere {'is' if fraud['open_alerts'] == 1 else 'are'} {fraud['open_alerts']} case"
                f"{'' if fraud['open_alerts'] == 1 else 's'} with our fraud team under review, though — "
                "an analyst will be in touch."
            )
        return (
            clean
            + "\n\nIf you've spotted something that looks wrong to you, tell me roughly when it "
            "happened and I'll pull that period up. I can also block your card if you're worried.",
            None,
        )

    refs = [str(x.get("transaction_id")) for x in txs if x.get("transaction_id")]
    ctx.update(
        {
            "tx_pick_pending": {
                "refs": refs,
                "purpose": "fraud",
                "range": range_key,
                "asked_at": datetime.now(timezone.utc).isoformat(),
            },
            "last_action": "listed_transactions",
            "last_filter": ["BLOCK", "REQUEST_OTP"],
            "last_limit": 10,
            "last_offset": 0,
            "pdf_range": range_key,
            "pdf_offer_pending": False,
        }
    )
    session.metadata_ = ctx
    await db.flush()

    blocked = sum(1 for x in txs if x.get("model_decision") == "BLOCK")
    held = sum(1 for x in txs if x.get("model_decision") == "REQUEST_OTP")
    counts: List[str] = []
    if blocked:
        counts.append(f"{blocked} blocked outright")
    if held:
        counts.append(f"{held} held for an OTP check")
    summary = " and ".join(counts) if counts else f"{len(txs)} flagged"

    tail = ""
    if fraud.get("confirmed_fraud"):
        tail += (
            f"\n\n{fraud['confirmed_fraud']} of these {'has' if fraud['confirmed_fraud'] == 1 else 'have'} since "
            "been confirmed as fraud by our team."
        )
    if fraud.get("open_alerts"):
        tail += f"\n\n{fraud['open_alerts']} case{'' if fraud['open_alerts'] == 1 else 's'} still under review."

    _log_care_event(
        {
            "kind": "care_reply",
            "source": "fraud_history",
            "intent": "FRAUD_HISTORY",
            "user_message": user_message,
            "range": range_key,
            "count": len(txs),
        }
    )
    # With a single row there is no number to choose between, and asking for one reads as a form
    # rather than a conversation — the customer sees "1." and "tell me the number of any one",
    # and reasonably asks "which number?". Ask the question that actually has an answer.
    if len(txs) == 1:
        closing = (
            "\n\nWant the full detail on it — including why our checks stopped it? Just say so. "
            "If you don't recognise this payment I can block your card straight away, or put "
            "you through to our fraud team."
        )
        actions = ["Full details", "I don't recognise it", "Block my card", "Talk to fraud team"]
    else:
        closing = (
            f"\n\nReply with a number from 1 to {len(txs)} for the full detail on that one — "
            "including why it was flagged. If you don't recognise one of these, I can block "
            "your card straight away, or put you through to our fraud team."
        )
        actions = [f"{i + 1}" for i in range(min(len(txs), 4))] + ["Block my card"]
    if fraud.get("open_alerts"):
        # The reply volunteers "N cases still under review", so offer the obvious next question
        # rather than waiting to be asked one it used to fail on.
        actions.insert(1, "Which case is under review?")
    set_turn_actions(actions)
    return (
        f"Yes — over {label} our fraud engine stepped in on {len(txs)} of your transactions "
        f"({summary}):\n\n"
        + _format_tx_list_for_pick(txs, bank)
        + tail
        + closing,
        None,
    )


async def _open_fraud_cases(
    db: AsyncSession,
    bank: TenantBank,
    customer: Customer,
    limit: int = 10,
) -> List[tuple[Any, Any]]:
    """This customer's open fraud alerts with their transactions, newest first.

    One query, two callers: the deterministic "which case is under review?" reply and the facts
    block handed to the grounded follow-up path. They must never disagree about what is open.
    """
    return list(
        (
            await db.execute(
                select(FraudAlert, Transaction)
                .join(Transaction, Transaction.id == FraudAlert.transaction_id, isouter=True)
                .where(
                    FraudAlert.tenant_id == bank.id,
                    FraudAlert.customer_id == customer.id,
                    FraudAlert.status.in_(("OPEN", "IN_REVIEW", "PENDING")),
                )
                .order_by(FraudAlert.created_at.desc())
                .limit(limit)
            )
        ).all()
    )


async def _open_cases_reply(
    db: AsyncSession,
    bank: TenantBank,
    customer: Customer,
    session: ChatSession,
) -> tuple[str, str | None]:
    """Which of this customer's fraud cases are still open, and on what payments.

    The fraud reply already tells the customer "1 case still under review" — it reads that off
    a COUNT of open alerts — and then had nothing to say when they asked which one. The count
    and the cases come from the same table, so the answer was one join away the whole time.

    Alerts are joined to their transactions so the case can be named by the payment it is about;
    a case whose transaction has gone is still reported rather than silently dropped, because
    the customer was told a number and that number has to add up.
    """
    tz = ZoneInfo(((bank.tone_config or {}).get("timezone") or "Africa/Accra").strip())
    rows = await _open_fraud_cases(db, bank, customer)

    if not rows:
        _log_care_event(
            {"kind": "care_reply", "source": "open_cases_none", "intent": "FRAUD_CASE_STATUS"}
        )
        set_turn_actions(["Show flagged transactions", "What's my balance?", "Talk to agent"])
        return (
            "You have no fraud cases open with our team right now — nothing is waiting on a "
            "review. If something still looks wrong to you, tell me roughly when it happened "
            "and I'll pull that period up.",
            None,
        )

    def _when(value: Any) -> str:
        if not value:
            return "—"
        try:
            return value.astimezone(tz).strftime("%d %b %Y, %H:%M")
        except (AttributeError, ValueError, TypeError):
            return str(value)

    lines: List[str] = []
    refs: List[str] = []
    for alert, tx in rows:
        bits: List[str] = []
        if tx is not None:
            try:
                amount = f"{float(tx.amount or 0):,.2f} {tx.currency or ''}".strip()
            except (TypeError, ValueError):
                amount = f"{tx.amount} {tx.currency or ''}".strip()
            bits.append(f"{_when(tx.tx_timestamp)} · {amount}")
            where = tx.merchant_name or tx.merchant_category or tx.channel
            if where:
                bits.append(str(where))
            if tx.external_tx_id:
                refs.append(str(tx.external_tx_id))
        else:
            # The count the customer was quoted includes this case, so it is reported either
            # way rather than quietly dropped for want of a payment to name it by.
            bits.append("the payment is no longer on your account")
        status = (alert.status or "OPEN").replace("_", " ").lower()
        alert_type = (alert.alert_type or "").replace("_", " ").lower()
        line = f"• {' · '.join(b for b in bits if b)} — raised {_when(alert.created_at)}, {status}"
        if alert_type:
            line += f" ({alert_type})"
        if tx is not None and tx.external_tx_id:
            line += f"\n   Transaction ID: {tx.external_tx_id}"
        lines.append(line)

    # Leave the list pickable: "why was it flagged" on the next turn then resolves to these
    # payments instead of starting over.
    if refs:
        ctx = dict(session.metadata_ or {})
        ctx["tx_pick_pending"] = {
            "refs": refs,
            "purpose": "fraud",
            "range": "all",
            "asked_at": datetime.now(timezone.utc).isoformat(),
        }
        session.metadata_ = ctx
        await db.flush()

    plural = len(rows) != 1
    header = (
        f"{'Those are the ' + str(len(rows)) + ' cases' if plural else 'That is the one case'} "
        f"our fraud team still {'have' if plural else 'has'} open on your account:"
    )
    _log_care_event(
        {"kind": "care_reply", "source": "open_cases", "intent": "FRAUD_CASE_STATUS",
         "count": len(rows)}
    )
    set_turn_actions(
        ["Why was it flagged?", "I don't recognise it", "Block my card", "Talk to fraud team"]
    )
    # An open case means an analyst has it; say what happens next rather than leaving the
    # customer to ask. What we must NOT do is guess a completion time on the team's behalf.
    return (
        header
        + "\n\n"
        + "\n".join(lines)
        + "\n\nAn analyst reviews each one and the outcome is recorded against the payment — "
        "I'll be able to tell you as soon as that happens. Ask me why it was flagged and I'll "
        "show you what our checks saw.",
        None,
    )


async def _statement_build_stages(
    db: AsyncSession,
    bank: TenantBank,
    pdf_url: str,
):
    """Build the statement for ``pdf_url``, yielding a progress line per completed step.

    Why this exists: "generating" a statement used to mean minting a signed token, which is
    instant, so the customer saw one line — "Done, tap Download PDF statement" — and the document
    was not built until they tapped it. The wait was simply moved to the download, where there is
    no way to explain it.

    Every line yielded here follows work that has actually finished, and the figures in them are
    read off that work: the period comes from the token, the count from the query, the size from
    the rendered bytes. None of it is a timed animation — if a step is slow the customer sees the
    previous line for longer, which is the truth. The rendered document is cached under the same
    identity the download route looks up, so the tap serves these bytes instead of repeating the
    work.

    Yields plain strings; any failure ends the progress quietly, because the download link already
    works on its own and a broken progress display must not cost the customer their statement.
    """
    token = (pdf_url or "").partition("token=")[2]
    if not token:
        return
    try:
        payload = jwt.decode(
            token,
            settings.care_jwt_secret,
            algorithms=["HS256"],
            audience="bankai-care-pdf",
        )
    except Exception:  # noqa: BLE001 - a link we cannot read is one we cannot narrate
        return

    customer_external_id = str(payload.get("customer_external_id") or "")
    range_key = str(payload.get("range") or "")
    if not customer_external_id or not range_key:
        return

    tz_name = ((bank.tone_config or {}).get("timezone") or "Africa/Accra").strip()
    label = range_key.replace("_", " ")

    try:
        yield f"Checking the period — {label}…"
        time_range = parse_time_range(time_range_key=range_key, tz_name=tz_name)

        customer = await _resolve_customer(db, bank, customer_external_id)
        if customer is None:
            return

        yield "Pulling your transactions…"
        stats = await customer_transaction_stats(
            db=db, bank=bank, customer=customer, time_range=time_range
        )
        txs = await list_customer_transactions(
            db=db,
            bank=bank,
            customer=customer,
            time_range=time_range,
            limit=STATEMENT_MAX_ROWS,
            max_rows=STATEMENT_MAX_ROWS,
        )

        count = len(txs)
        yield (
            f"Found {count} payment{'' if count == 1 else 's'} — arranging them by date…"
            if count
            else "No payments in that period — preparing an empty statement…"
        )
        rows = [
            StatementRow(
                timestamp=(
                    datetime.fromisoformat((t.get("timestamp") or "").replace("Z", "+00:00"))
                    if t.get("timestamp")
                    else None
                ),
                transaction_id=str(t.get("transaction_id") or ""),
                amount=float(t.get("amount") or 0.0),
                currency=str(t.get("currency") or ""),
                merchant=t.get("merchant"),
                merchant_category=t.get("merchant_category"),
                decision=t.get("model_decision"),
            )
            for t in txs
        ]

        yield "Drawing up the document…"
        bank_name = (bank.tone_config or {}).get("bank_name") or "BankAI"
        # On a worker thread: reportlab lays the whole document out synchronously, and on a long
        # statement that would hold the event loop for every other request on the process.
        pdf_bytes = await asyncio.to_thread(
            render_statement_pdf,
            bank_name=str(bank_name),
            customer_external_id=customer_external_id,
            range_label=label,
            tz_name=tz_name,
            rows=rows,
            stats=stats,
        )

        cache_statement(
            statement_cache_key(str(bank.id), customer_external_id, range_key), pdf_bytes
        )
        yield f"Ready — {len(pdf_bytes) // 1024} KB. Signing your download link…"
        _log_care_event(
            {
                "kind": "care_statement_built",
                "range": range_key,
                "rows": count,
                "bytes": len(pdf_bytes),
            }
        )
    except Exception:  # noqa: BLE001 - the token URL still renders on demand
        logger.warning("care_statement_prebuild_failed", exc_info=True)
        return


async def _build_followup_grounding(
    db: AsyncSession,
    bank: TenantBank,
    customer: Customer,
    session: ChatSession,
    profile: Dict[str, Any] | None,
) -> str | None:
    """The facts a grounded follow-up may be answered from, or None if there are none.

    Assembled per turn from the database rather than from the conversation, so the model is
    answering about the account as it is now. Three sources, in the order a customer refers to
    them: the rows we last put on screen, the cases still open, and the account-level tallies.

    Deliberately excluded: risk scores and model confidence. The engine's own rule is that a
    customer is told the *decision* and never the score — a score invites an argument it cannot
    win and means nothing to them — so the number is not placed where the model could repeat it.

    Returns None when there is nothing account-specific to talk about. That matters: with no
    facts, this path must not run at all, or it becomes a general-purpose chatbot wearing a
    bank's name.
    """
    tz = ZoneInfo(((bank.tone_config or {}).get("timezone") or "Africa/Accra").strip())

    def _when(value: Any) -> str:
        if not value:
            return "unknown"
        try:
            return value.astimezone(tz).strftime("%d %b %Y, %H:%M")
        except (AttributeError, ValueError, TypeError):
            return str(value)

    lines: List[str] = []
    ctx = session.metadata_ or {}

    # 1. The rows the customer is looking at. Only while the pick is fresh: grounding a
    #    follow-up on a list from an hour ago answers a question about a different screen.
    pick = ctx.get("tx_pick_pending")
    refs: List[str] = []
    if _pending_is_fresh(pick, _TX_RANGE_PENDING_TTL_SECONDS):
        refs = [str(r) for r in (pick.get("refs") or [])][:5]
    if refs:
        lines.append("Transactions just listed for this customer, in the order shown:")
        for i, ref in enumerate(refs, start=1):
            detail = await fetch_customer_transaction_detail(
                db=db, bank=bank, customer=customer, ref=ref
            )
            if not detail:
                continue
            # Formatted the way the customer was shown it, not as raw ISO. The validator compares
            # the numbers in the model's answer against this text, so a date written here in a
            # different format from the one on screen would make the on-screen form look invented.
            when = detail.get("timestamp")
            if when:
                try:
                    when = (
                        datetime.fromisoformat(str(when).replace("Z", "+00:00"))
                        .astimezone(tz)
                        .strftime("%d %b %Y, %H:%M")
                    )
                except (ValueError, TypeError):
                    when = str(when)
            bits = [
                f"{i}. transaction id {ref}",
                f"when {when or 'unknown'}",
                f"amount {detail.get('amount')} {detail.get('currency') or ''}".strip(),
            ]
            where = detail.get("merchant_name") or detail.get("merchant_category")
            if where:
                bits.append(f"merchant/category {where}")
            if detail.get("channel"):
                bits.append(f"channel {detail['channel']}")
            if detail.get("status"):
                bits.append(f"payment status {detail['status']}")
            decision = detail.get("model_decision")
            if decision == "BLOCK":
                bits.append("fraud outcome: blocked by our checks")
            elif decision == "REQUEST_OTP":
                bits.append("fraud outcome: held for an extra verification check")
            elif decision:
                bits.append("fraud outcome: allowed through")
            reasons = detail.get("reason_codes")
            if reasons:
                joined = (
                    ", ".join(str(r) for r in reasons)
                    if isinstance(reasons, (list, tuple))
                    else str(reasons)
                )
                bits.append(f"why it was flagged: {joined}")
            outcome = detail.get("outcome_classification")
            if outcome:
                bits.append(f"reviewed outcome: {str(outcome).replace('_', ' ').lower()}")
            lines.append("  " + " · ".join(bits))

    # 2. Open cases, from the same query the deterministic reply uses.
    cases = await _open_fraud_cases(db, bank, customer, limit=5)
    if cases:
        lines.append(f"Fraud cases still open with the bank's team: {len(cases)}.")
        for alert, tx in cases:
            bits = [f"raised {_when(getattr(alert, 'created_at', None))}"]
            status = (getattr(alert, "status", None) or "OPEN").replace("_", " ").lower()
            bits.append(f"case status {status}")
            atype = (getattr(alert, "alert_type", None) or "").replace("_", " ").lower()
            if atype:
                bits.append(f"case type {atype}")
            if tx is not None:
                try:
                    amt = f"{float(tx.amount or 0):,.2f}"
                except (TypeError, ValueError):
                    amt = str(tx.amount)
                bits.append(f"on the payment of {amt} {tx.currency or ''}".strip())
                bits.append(f"made {_when(tx.tx_timestamp)}")
                if tx.external_tx_id:
                    bits.append(f"transaction id {tx.external_tx_id}")
            else:
                bits.append("the related payment is no longer on the account")
            lines.append("  - " + " · ".join(bits))
        lines.append(
            "  An analyst reviews each open case and records the outcome against the payment. "
            "There is no promised completion date."
        )

    # 3. Account-level tallies the customer may ask to compare against.
    fraud = (profile or {}).get("fraud") or {}
    tally = []
    for key, label in (
        ("scored_transactions", "payments screened by the fraud engine"),
        ("blocked", "payments blocked"),
        ("otp_challenged", "payments held for a verification check"),
        ("confirmed_fraud", "cases confirmed as fraud by the team"),
        ("false_positives", "flagged payments found to be genuine"),
        ("open_alerts", "cases still under review"),
    ):
        if fraud.get(key):
            tally.append(f"{fraud[key]} {label}")
    if tally:
        lines.append("Totals over this customer's full history: " + "; ".join(tally) + ".")

    # 4. What normal looks like for this customer, so "was that a big payment for me?" has an
    #    answer. Without these the model could only say it had no basis to compare — truthful,
    #    but the comparison is the whole question, and the figures are already computed.
    behaviour = (profile or {}).get("behaviour") or {}
    norms = []
    # Median first, because it is the figure the comparison should turn on. An average is dragged
    # up by exactly the outlier a fraud question tends to be about, so answering "was that big for
    # me?" from the average understates how unusual the payment was.
    if behaviour.get("median_transaction"):
        norms.append(f"their typical (median) payment is {float(behaviour['median_transaction']):,.2f}")
    if behaviour.get("avg_transaction"):
        norms.append(f"their average payment is {float(behaviour['avg_transaction']):,.2f}")
    if behaviour.get("max_transaction"):
        norms.append(f"their largest ever payment is {float(behaviour['max_transaction']):,.2f}")
    if behaviour.get("usual_country"):
        norms.append(f"they usually transact in {behaviour['usual_country']}")
    if behaviour.get("transactions_per_7d"):
        norms.append(f"they make about {float(behaviour['transactions_per_7d']):,.1f} payments a week")
    if norms:
        lines.append("This customer's normal pattern: " + "; ".join(norms) + ".")

    if not lines:
        return None
    return "\n".join(lines)


async def _maybe_transaction_detail_lookup_reply(
    db: AsyncSession,
    bank: TenantBank,
    customer: Customer,
    session: ChatSession,
    user_message: str,
) -> tuple[str, str | None] | None:
    """
    Multi-turn: ask for transaction ID, then return DB+fraud details for that payment (this customer only).
    """
    tnorm = _normalize_phrase(user_message)
    ctx = session.metadata_ or {}
    pending = ctx.get("tx_id_lookup_pending") is True

    if pending and "thank" in tnorm and len(tnorm) < 48:
        session.metadata_ = {**ctx, "tx_id_lookup_pending": False}
        await db.flush()
        return "You're welcome! If you need another transaction checked, just ask.", None

    if pending and _cancel_tx_lookup_phrase(tnorm):
        session.metadata_ = {**ctx, "tx_id_lookup_pending": False}
        await db.flush()
        return "Okay — cancelled. Tell me if you need anything else.", None

    ref = _extract_transaction_ref(user_message)

    if pending:
        pivot = any(
            p in tnorm
            for p in (
                "show ",
                "list ",
                "how many",
                "statement",
                "pdf",
                "transaction history",
                "recent transactions",
            )
        )
        if pivot:
            session.metadata_ = {**ctx, "tx_id_lookup_pending": False}
            await db.flush()
            return None
        if not ref:
            # Only reachable for a session that was already waiting on an id when this
            # deployed. Convert it to the date-frame question rather than repeating a
            # demand the customer has already failed to satisfy once.
            session.metadata_ = {
                **ctx,
                "tx_id_lookup_pending": False,
                "tx_range_pending": {
                    "purpose": "detail",
                    "asked_at": datetime.now(timezone.utc).isoformat(),
                },
            }
            await db.flush()
            set_turn_actions(_RANGE_PROMPT_CHIPS)
            return (
                "You don't need the ID — I can find it from the date. Roughly when was it?\n\n"
                + _RANGE_PROMPT_OPTIONS
                + "\n\nOr say **cancel**.",
                None,
            )
        detail = await fetch_customer_transaction_detail(
            db=db, bank=bank, customer=customer, ref=ref
        )
        session.metadata_ = {**ctx, "tx_id_lookup_pending": False}
        await db.flush()
        if not detail:
            return (
                f"I couldn't find **{ref}** on your account. Check the ID or open **View transactions** and copy it from the payment details.",
                None,
            )
        _log_care_event(
            {
                "kind": "care_reply",
                "source": "transaction_detail_lookup",
                "intent": "TRANSACTION_DETAIL_LOOKUP",
                "user_message": user_message,
                "ref": ref,
            }
        )
        return _format_transaction_detail_for_care(detail, bank), None

    if ref and (_ref_pairs_with_lookup_intent(tnorm, ref) or _message_is_bare_ref(user_message, ref)):
        detail = await fetch_customer_transaction_detail(
            db=db, bank=bank, customer=customer, ref=ref
        )
        if detail:
            _log_care_event(
                {
                    "kind": "care_reply",
                    "source": "transaction_detail_lookup",
                    "intent": "TRANSACTION_DETAIL_LOOKUP",
                    "user_message": user_message,
                    "ref": ref,
                    "single_shot": True,
                }
            )
            return _format_transaction_detail_for_care(detail, bank), None
        return (
            f"I couldn't find **{ref}** on your account. Double-check the transaction ID.",
            None,
        )

    # An account-scoped fraud question ("any suspicious transactions last month?") reads as a
    # dispute trigger to _wants_transaction_detail_lookup, but the customer is asking what
    # the bank found, not reporting one payment. _fraud_history_reply answers that properly.
    if _wants_fraud_history(user_message):
        return None

    if _wants_transaction_detail_lookup(user_message) and not ref:
        # Ask *when*, not *which id*. The customer knows when they paid; requiring an id
        # they have to go and look up in another screen is the bank's problem being handed
        # to the customer. Once they name a period, _maybe_tx_range_flow_reply lists the
        # matches and they pick one by number — an id is a shortcut, never a prerequisite.
        session.metadata_ = {
            **ctx,
            "tx_id_lookup_pending": False,
            "tx_range_pending": {
                "purpose": "detail",
                "asked_at": datetime.now(timezone.utc).isoformat(),
            },
        }
        await db.flush()
        _log_care_event(
            {
                "kind": "care_tx_range_prompt",
                "user_message": user_message,
            }
        )
        set_turn_actions(_RANGE_PROMPT_CHIPS)
        return (
            "I can pull that payment up and show you exactly what our fraud checks decided on it. "
            "I just need to know roughly **when** it happened so I look in the right place:\n\n"
            + _RANGE_PROMPT_OPTIONS
            + "\n\nTell me the period and I'll list what I find, then you can pick the one you mean. "
            "If you already have the transaction ID, paste it and I'll go straight there.",
            None,
        )

    return None


async def _maybe_tx_analytics_reply(
    db: AsyncSession,
    bank: TenantBank,
    customer: Customer | None,
    session: ChatSession,
    user_message: str,
) -> tuple[str, str | None] | None:
    """
    Answer user questions about *their* transactions using DB queries.

    This is deliberately deterministic: the request is scoped to the resolved
    Customer row, so it can't leak other users' data.
    """
    if customer is None:
        return None

    t = _normalize_phrase(user_message)
    if not t:
        return None

    # Stand down while a card-action consent is outstanding, and for any message that is
    # asking for a card action. Without this, "block my card" matches the decision-filter
    # keyword "block" further down and gets answered with a breakdown of how many of the
    # customer's transactions the fraud engine blocked — a plausible-looking non-answer to
    # an urgent request. The card handler owns these turns; this path must not race it.
    if has_pending_action(session) or detect_card_action(user_message) is not None:
        return None

    # Likewise stand down for account-scoped fraud questions. This path answers "has anything
    # been flagged?" with a decision histogram — technically derived from the right rows, but
    # a customer asking whether they've been defrauded needs to see *which* transactions, not
    # a tally. _fraud_history_reply lists them.
    if _wants_fraud_history(user_message):
        return None

    ctx = session.metadata_ or {}

    # PDF follow-up: if we previously offered a statement and user agrees, generate link.
    pdf_pending = bool((session.metadata_ or {}).get("pdf_offer_pending"))
    wants_repeat = t in ("again", "do it again", "repeat", "redo", "run it again")
    dissatisfaction = any(
        k in t
        for k in (
            "do it properly",
            "not working",
            "doesnt work",
            "i dont like",
            "i do not like",
            "this is bad",
            "terrible",
            "fix it",
        )
    )

    # If the user moved into a non-transaction security topic while a PDF was
    # pending from the previous turn, cancel the pending PDF flow.
    # This prevents unrelated messages (e.g. PIN reset) from triggering
    # "Done — tap Download PDF statement" after the user presses a lingering "Yes".
    security_interrupt = any(
        k in t
        for k in (
            "pin",
            "reset pin",
            "change pin",
            "forgot pin",
            "password",
            "passcode",
            "phishing",
            "phish",
            "smishing",
            "otp",
            "one time password",
            "block card",
            "card block",
            "freeze card",
            "unlock account",
            "account locked",
        )
    )
    transaction_mention = any(
        k in t
        for k in (
            "transaction",
            "transactions",
            "statement",
            "fraud",
            "approved",
            "limited approval",
            "decision",
        )
    )
    if pdf_pending and security_interrupt and not transaction_mention:
        session.metadata_ = {**ctx, "pdf_offer_pending": False}
        pdf_pending = False
        await db.flush()

    def _regen_pdf(range_key_saved: str) -> tuple[str, str]:
        now = int(datetime.now(timezone.utc).timestamp())
        token = jwt.encode(
            {
                "iss": "bankai",
                "aud": "bankai-care-pdf",
                "tenant_id": str(bank.id),
                "customer_external_id": customer.external_id if customer else None,
                "range": str(range_key_saved),
                "iat": now,
                "exp": now + 60 * 5,
            },
            settings.care_jwt_secret,
            algorithm="HS256",
        )
        pdf_url = "/api/v1/care/statement.pdf?token=" + token
        return token, pdf_url

    if wants_repeat:
        # If user asks to repeat and we recently offered/generated a PDF, regenerate it.
        range_key_saved = ctx.get("pdf_range") or ctx.get("last_range")
        if range_key_saved:
            token, pdf_url = _regen_pdf(str(range_key_saved))
            session.metadata_ = {**ctx, "pdf_offer_pending": False, "pdf_last_token": token, "last_action": "generated_pdf"}
            await db.flush()
            return "Sure — I regenerated your PDF statement. Tap “Download PDF statement”.", pdf_url

    # If user is unhappy while in a PDF flow, keep them on the PDF track.
    if dissatisfaction and (ctx.get("pdf_range") or ctx.get("pdf_last_token") or ctx.get("last_action") in ("generated_pdf", "listed_transactions", "counted_transactions")):
        rk = str(ctx.get("pdf_range") or ctx.get("last_range") or "this_week")
        token, pdf_url = _regen_pdf(rk)
        session.metadata_ = {**ctx, "pdf_offer_pending": False, "pdf_last_token": token, "last_action": "generated_pdf"}
        await db.flush()
        return (
            "Got you. I regenerated it properly. Tap “Download PDF statement”. If the button isn’t visible, scroll a bit and try again.",
            pdf_url,
        )

    if pdf_pending:
        agree = (
            t in ("yes", "y", "ok", "okay", "sure", "yes please")
            or ("generate" in t and "pdf" in t)
            or (t == "pdf")
        )
        if agree:
            range_key_saved = (session.metadata_ or {}).get("pdf_range") or "this_week"
            token, pdf_url = _regen_pdf(str(range_key_saved))
            session.metadata_ = {**ctx, "pdf_offer_pending": False, "pdf_last_token": token, "last_action": "generated_pdf"}
            await db.flush()
            return "Done — tap “Download PDF statement”.", pdf_url
        if t in ("no", "nope") or "not now" in t:
            session.metadata_ = {**ctx, "pdf_offer_pending": False}
            await db.flush()
            return "No problem — tell me anytime if you want a PDF statement.", None

    # Contextual follow-ups (no explicit keywords needed)
    wants_more = t in ("more", "next", "show more", "next page")
    wants_prev = t in ("prev", "previous", "back", "prior")
    wants_download = ("download" in t and ("pdf" in t or "statement" in t)) or t in ("download it", "download", "statement", "pdf statement")

    last_action = ctx.get("last_action")
    if last_action in ("listed_transactions", "counted_transactions"):
        # Allow range-only follow-up like "this week" / "yesterday" to reuse last action.
        range_only = t in ("today", "yesterday", "this week", "this month", "recent", "all", "since monday") or ("between " in t) or ("last " in t and " day" in t)
        if wants_download:
            # Generate PDF for last range immediately.
            range_key_saved = ctx.get("last_range") or "this_week"
            now = int(datetime.now(timezone.utc).timestamp())
            token = jwt.encode(
                {
                    "iss": "bankai",
                    "aud": "bankai-care-pdf",
                    "tenant_id": str(bank.id),
                    "customer_external_id": customer.external_id if customer else None,
                    "range": str(range_key_saved),
                    "iat": now,
                    "exp": now + 60 * 5,
                },
                settings.care_jwt_secret,
                algorithm="HS256",
            )
            session.metadata_ = {**ctx, "pdf_offer_pending": False, "pdf_last_token": token}
            await db.flush()
            return "Done — tap “Download PDF statement”.", "/api/v1/care/statement.pdf?token=" + token

    wants_count = any(k in t for k in ("how many", "count", "number of", "total"))
    wants_list = any(k in t for k in ("show", "list", "recent", "latest", "last ", "today", "yesterday"))
    mentions_tx = "transaction" in t or "transactions" in t or "txn" in t
    mentions_decision = any(k in t for k in ("approved", "approve", "otp", "limited", "block", "blocked", "decision"))
    mentions_fraud = "fraud" in t or "fraudulent" in t or "scam" in t

    # SECURITY vs TRANSACTION-analytics disambiguation:
    # If the user is describing a scam (sms/email/calls asking for otp), treat it as
    # security guidance, not "OTP-related transaction decision" analytics.
    scam_context = any(
        k in t
        for k in (
            "sms",
            "text",
            "email",
            "call",
            "caller",
            "scam",
            "asked",
            "someone",
            "share",
            "sharing",
            "code",
            "verification",
            "one-time",
            "one time",
            "phish",
            "link",
            "website",
            "urgent",
            "act now",
            "verify",
            "suspicious",
        )
    )
    transaction_intent = any(
        k in t
        for k in (
            "transaction",
            "transactions",
            "txn",
            "history",
            "statement",
            "list",
            "show",
            "how many",
            "count",
            "total",
            "breakdown",
            "limited approval",
            "request otp",
            "approved",
            "decision",
        )
    )
    if _looks_like_security_request(user_message) and scam_context and not transaction_intent:
        return None

    # LLM router: consulted ONLY for messages that already smell like a transaction /
    # statement / pagination request, or a short follow-up inside an active transaction
    # flow. It is a full 7B generation, so running it on every turn cost seconds on
    # greetings, PIN resets and security questions that can never route here. The
    # keyword signals above stay the primary route; the router only refines them.
    llm_route = None
    if _tx_router_worthwhile(t, ctx, mentions_tx=mentions_tx, mentions_decision=mentions_decision,
                             mentions_fraud=mentions_fraud, wants_count=wants_count,
                             wants_list=wants_list, wants_download=wants_download,
                             wants_more=wants_more, wants_prev=wants_prev, pdf_pending=pdf_pending):
        if os.getenv("CARE_USE_LLM_ROUTER", "1") == "1":
            try:
                llm_route = route_message_llm(user_message, ctx)
            except Exception:
                llm_route = None
    if llm_route is not None:
        _log_care_event(
            {
                "kind": "care_router",
                "source": "llm_router",
                "session_id": str(session.metadata_.get("external_session_id") if session.metadata_ else ""),
                "customer_external_id": customer.external_id if customer else None,
                "user_message": user_message,
                "route": {
                    "intent": llm_route.intent,
                    "range": llm_route.range,
                    "decision": llm_route.decision,
                    "wants_pdf": llm_route.wants_pdf,
                    "confidence": llm_route.confidence,
                },
            }
        )

    # Override with LLM router if it produced a confident route.
    if llm_route and (llm_route.intent != "UNKNOWN") and ((llm_route.confidence or 0.75) >= 0.55):
        if llm_route.intent in ("PAGINATE_NEXT", "PAGINATE_PREV"):
            wants_more = llm_route.intent == "PAGINATE_NEXT"
            wants_prev = llm_route.intent == "PAGINATE_PREV"
            mentions_tx = False  # rely on context pagination handler below
            mentions_decision = False
            mentions_fraud = False
        if llm_route.intent in ("PDF_GENERATE", "PDF_REPEAT"):
            wants_download = True
        if llm_route.intent in ("TX_STATS", "TX_FRAUDLIKE_STATS"):
            wants_count = True
            wants_list = False
            mentions_tx = True
            mentions_fraud = llm_route.intent == "TX_FRAUDLIKE_STATS"
        if llm_route.intent in ("TX_LIST", "TX_FRAUDLIKE_LIST"):
            wants_list = True
            wants_count = False
            mentions_tx = True
            mentions_fraud = llm_route.intent == "TX_FRAUDLIKE_LIST"
        if llm_route.range:
            # Make the range parser see it
            t = t + " " + llm_route.range.lower()
        if llm_route.decision:
            t = t + " " + llm_route.decision.lower()

    if not (mentions_tx or mentions_decision or mentions_fraud):
        # Pagination follow-ups based purely on context
        if last_action == "listed_transactions" and (wants_more or wants_prev):
            tz_name = ((bank.tone_config or {}).get("timezone") or "Africa/Accra").strip()
            tz = ZoneInfo(tz_name)
            range_key = ctx.get("last_range") or "this_week"
            tr = parse_time_range(time_range_key=str(range_key), tz_name=tz_name)
            decision_in = ctx.get("last_filter")  # list[str] | None
            limit = int(ctx.get("last_limit") or 10)
            offset = int(ctx.get("last_offset") or 0)
            if wants_more:
                offset = offset + limit
            if wants_prev:
                offset = max(0, offset - limit)
            txs = await list_customer_transactions(
                db=db,
                bank=bank,
                customer=customer,
                time_range=tr,
                limit=limit,
                offset=offset,
                decision_in=decision_in,  # type: ignore[arg-type]
            )
            if not txs:
                return "No more transactions in that direction.", None

            def _fmt_ts(value: str | None) -> str:
                if not value:
                    return "—"
                try:
                    v = str(value).strip()
                    dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
                    dt = dt.astimezone(tz)
                    label = "GMT" if (tz_name == "Africa/Accra") else (dt.strftime("%Z") or tz_name)
                    return dt.strftime("%d %b %Y, %H:%M ") + label
                except Exception:
                    v = str(value).strip().replace("T", " ").replace("Z", "+00:00")
                    if "+00:00" in v:
                        v = v.split("+00:00", 1)[0]
                    if "." in v:
                        v = v.split(".", 1)[0]
                    return v

            lines = []
            for x in txs[:limit]:
                amt = x.get("amount")
                try:
                    amt_s = f"{float(amt):,.2f}" if amt is not None else "—"
                except Exception:
                    amt_s = str(amt) if amt is not None else "—"
                lines.append(
                    f"- {_fmt_ts(x.get('timestamp'))} · Transaction ID: {x.get('transaction_id','—')} · {amt_s} {x.get('currency') or ''} · "
                    f"{x.get('merchant') or x.get('merchant_category') or '—'} · {x.get('model_decision') or '—'}"
                )
            session.metadata_ = {**ctx, "last_offset": offset}
            await db.flush()
            return "More transactions (" + str(range_key).replace("_", " ") + "):\n" + "\n".join(lines), None

        return None

    # Time range
    range_key = None

    # Explicit date range: "between 2026-03-01 and 2026-03-10"
    mb = re.search(r"between\s+(\d{4}-\d{2}-\d{2})\s+and\s+(\d{4}-\d{2}-\d{2})", t)
    tz_name = ((bank.tone_config or {}).get("timezone") or "Africa/Accra").strip()
    tz = ZoneInfo(tz_name)

    if mb:
        try:
            # Interpret dates in bank timezone: [start 00:00, end 24:00)
            s_local = datetime.fromisoformat(mb.group(1)).replace(tzinfo=tz)
            e_local = datetime.fromisoformat(mb.group(2)).replace(tzinfo=tz) + timedelta(days=1)
            tr = TimeRange(start=s_local.astimezone(timezone.utc), end=e_local.astimezone(timezone.utc))
        except Exception:
            tr = parse_time_range(time_range_key="this_week", tz_name=tz_name)
        range_key = f"between {mb.group(1)} and {mb.group(2)}"
    else:
        tr = None

    m = re.search(r"last\s+(\d{1,3})\s+day", t)
    if m:
        range_key = f"last_{m.group(1)}d"
    elif "today" in t:
        range_key = "today"
    elif "yesterday" in t:
        range_key = "yesterday"
    elif "since monday" in t:
        range_key = "since_monday"
    elif "this week" in t or "week" in t:
        range_key = "this_week"
    elif "this month" in t or "month" in t:
        range_key = "this_month"
    elif "all" in t or "history" in t or "everything" in t or "ever" in t:
        range_key = "all"
    elif "recent" in t or "latest" in t or "last" in t:
        range_key = "recent"
    if tr is None:
        # Name the window that is actually being queried. parse_time_range treats a missing key
        # as all-time, but the label and the statement token below fall back to "this_week", so an
        # unnamed period listed the customer's whole history and captioned it "(this week)" — then
        # the PDF they accepted covered this week, found nothing, and arrived empty. The rows were
        # right and everything said about them was wrong.
        if range_key is None:
            range_key = "all"
        tr = parse_time_range(time_range_key=range_key, tz_name=tz_name)

    # If user said something like "today transaction" without "show/list/how many",
    # default to listing recent matching transactions.
    if mentions_tx and not wants_count and not wants_list and range_key in (
        "today",
        "yesterday",
        "this_week",
        "this_month",
        "recent",
        "all",
        "since_monday",
    ):
        wants_list = True

    # Decision filters
    decision_in: list[str] | None = None
    if mentions_fraud:
        decision_in = ["BLOCK", "REQUEST_OTP"]
    else:
        ds: list[str] = []
        if "approve" in t or "approved" in t:
            ds.append("APPROVE")
        if "limited" in t:
            ds.append("LIMITED_APPROVAL")
        if "otp" in t:
            ds.append("REQUEST_OTP")
        if "block" in t or "blocked" in t:
            ds.append("BLOCK")
        if ds:
            decision_in = list(dict.fromkeys(ds))

    def _fmt_ts(value: str | None) -> str:
        if not value:
            return "—"
        try:
            v = str(value).strip()
            # Handle common forms:
            # - 2026-03-18T00:42:34.196607+00:00
            # - 2026-03-18T00:42:34Z
            # - 2026-03-18 00:42:34.196607+00:00
            dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
            dt = dt.astimezone(tz)
            # Prefer stable bank label for users (e.g. "GMT"), but fall back to tz abbreviation.
            label = "GMT" if (tz_name == "Africa/Accra") else (dt.strftime("%Z") or tz_name)
            # Always human-friendly, no seconds/micros.
            return dt.strftime("%d %b %Y, %H:%M ") + label
        except Exception:
            # Last-resort: keep it readable without duplicating parts.
            v = str(value).strip()
            v = v.replace("T", " ").replace("Z", "+00:00")
            if "+00:00" in v:
                v = v.split("+00:00", 1)[0]
            if "." in v:
                v = v.split(".", 1)[0]
            return v

    if wants_list and (mentions_tx or mentions_fraud or mentions_decision):
        limit = 10
        offset = 0
        txs = await list_customer_transactions(
            db=db,
            bank=bank,
            customer=customer,
            time_range=tr,
            limit=limit,
            offset=offset,
            decision_in=decision_in,  # type: ignore[arg-type]
        )
        if not txs:
            return "I couldn’t find any matching transactions for that period.", None
        lines = []
        for x in txs[:limit]:
            amt = x.get("amount")
            try:
                amt_s = f"{float(amt):,.2f}" if amt is not None else "—"
            except Exception:
                amt_s = str(amt) if amt is not None else "—"
            lines.append(
                f"- {_fmt_ts(x.get('timestamp'))} · Transaction ID: {x.get('transaction_id','—')} · {amt_s} {x.get('currency') or ''} · "
                f"{x.get('merchant') or x.get('merchant_category') or '—'} · {x.get('model_decision') or '—'}"
            )
        period = range_key or "this_week"
        if mentions_fraud:
            reply = (
                "Here are your fraud-like transactions (blocked or OTP-required) ("
                + period.replace("_", " ")
                + "):\n"
                + "\n".join(lines)
            )
        else:
            reply = "Here are your matching transactions (" + period.replace("_", " ") + "):\n" + "\n".join(lines)

        session.metadata_ = {
            **ctx,
            "pdf_offer_pending": True,
            "pdf_range": range_key or "this_week",
            "last_action": "listed_transactions",
            "last_range": range_key or "this_week",
            "last_filter": decision_in,
            "last_limit": limit,
            "last_offset": offset,
        }
        await db.flush()
        return reply + "\n\nI can generate a PDF statement for this period. Reply “yes” if you’d like one.", None

    if wants_count or mentions_decision or mentions_fraud:
        stats = await customer_transaction_stats(db=db, bank=bank, customer=customer, time_range=tr)
        by = stats.get("by_decision") or {}
        period = (range_key or "this_week").replace("_", " ")
        parts = []
        for k in ("APPROVE", "LIMITED_APPROVAL", "REQUEST_OTP", "BLOCK"):
            if k in by:
                parts.append(f"{k}: {by.get(k)}")
        total = stats.get("total_transactions", 0)
        scored = stats.get("scored_transactions", 0)
        fraud_like = stats.get("fraud_like_transactions", 0)
        detail = ", ".join(parts) if parts else "No scored decisions yet."
        if mentions_fraud:
            reply = (
                f"Over {period}, you have {fraud_like} fraud-like transactions "
                f"(blocked or OTP-required). Breakdown: {detail}"
            )
        else:
            reply = (
                f"Over {period}, you have {total} transactions ({scored} scored by the fraud engine). "
                f"Decision breakdown: {detail}"
            )

        session.metadata_ = {
            **ctx,
            "pdf_offer_pending": True,
            "pdf_range": range_key or "this_week",
            "last_action": "counted_transactions",
            "last_range": range_key or "this_week",
            "last_filter": decision_in,
        }
        await db.flush()
        return reply + "\n\nI can also generate a PDF statement for this period. Reply “yes” if you’d like one.", None

    return None


async def _get_or_create_session(
    db: AsyncSession,
    bank: TenantBank,
    session_id: str,
    channel: str,
) -> ChatSession:
    result = await db.execute(
        select(ChatSession).where(
            ChatSession.tenant_id == bank.id,
            ChatSession.metadata_["external_session_id"].as_string() == session_id,
        )
    )
    session = result.scalar_one_or_none()
    if session is not None:
        return session

    # Create a new chat session
    session = ChatSession(
        tenant_id=bank.id,
        customer_id=None,
        channel=channel,
        metadata_={"external_session_id": session_id},
    )
    db.add(session)
    await db.flush()
    return session


async def _resolve_customer(
    db: AsyncSession,
    bank: TenantBank,
    external_id: str | None,
) -> Customer | None:
    if not external_id:
        return None
    result = await db.execute(
        select(Customer).where(
            Customer.tenant_id == bank.id,
            Customer.external_id == external_id,
        )
    )
    return result.scalar_one_or_none()


async def _recent_transactions(
    db: AsyncSession,
    bank: TenantBank,
    customer: Customer | None,
    limit: int = 10,
) -> List[Transaction]:
    if customer is None:
        return []
    result = await db.execute(
        select(Transaction)
        .where(
            Transaction.tenant_id == bank.id,
            Transaction.customer_id == customer.id,
        )
        .order_by(Transaction.tx_timestamp.desc())
        .limit(limit)
    )
    return list(result.scalars().all())


async def _summarise_customer_context(
    db: AsyncSession,
    bank: TenantBank,
    customer: Customer | None,
) -> Dict[str, Any]:
    if customer is None:
        return {
            "has_customer": False,
        }
    txns = await _recent_transactions(db, bank, customer, limit=10)
    recent = [
        {
            "amount": float(t.amount),
            "currency": t.currency,
            "merchant": t.merchant_name,
            "category": t.merchant_category,
            "country": t.location_country,
            "channel": t.channel,
            "timestamp": t.tx_timestamp.isoformat(),
            "status": t.status,
        }
        for t in txns
    ]
    return {
        "has_customer": True,
        "customer_external_id": customer.external_id,
        "risk_score": customer.risk_score,
        "account_count": customer.account_count,
        "is_flagged": customer.is_flagged,
        "recent_transactions": recent,
    }


def _build_intent_actions(intents: List[Dict], out_of_scope: Dict) -> Tuple[Dict[str, List[str]], List[str]]:
    actions: Dict[str, List[str]] = {"GENERAL_SUPPORT": ["View transactions", "Raise dispute", "Talk to agent"]}
    for r in intents:
        aid = (r.get("id") or "").strip()
        if aid and isinstance(r.get("suggested_actions"), list):
            actions[aid] = [str(a) for a in r["suggested_actions"]]
    oos = out_of_scope.get("suggested_actions")
    oos_actions = list(oos) if isinstance(oos, list) else []
    return actions, oos_actions


_CARE_RULES_DIR = Path(__file__).resolve().parent.parent / "ml" / "data"
_CARE_INTENTS, _CARE_OUT_OF_SCOPE = load_intent_rules(_CARE_RULES_DIR)
INTENT_ACTIONS, OUT_OF_SCOPE_ACTIONS = _build_intent_actions(_CARE_INTENTS, _CARE_OUT_OF_SCOPE)

# Intents where we always want a human in the loop for anything account‑specific
# and should explicitly nudge the user to escalate rather than acting purely
# as self‑service help.
REQUIRES_HUMAN_CONFIRMATION: set[str] = {
    "LOAN_APPLICATION",
    "FRAUD_DISPUTE",
    "ACCOUNT_LOCKED",
    "CARD_BLOCK",
    "PIN_RESET",
    "COMPLAINT",
}


def summarise_care_events(window_hours: int = 24, tenant_id: str | None = None) -> Dict[str, Any]:
    """Summarise recent care behaviour from the JSONL log for a quick health check.

    Scans backend/app/logs/care_events.log for the last `window_hours`.

    ``tenant_id`` restricts the summary to one bank. It is not optional in spirit: the log is
    a single file shared by every tenant, so summing it whole showed each bank the others'
    conversation volume, intent mix and escalation rate. Events written before tenant
    stamping have no id and are excluded from a tenant-scoped view rather than folded into
    whichever bank happens to be asking.
    """
    path = Path(__file__).resolve().parents[1] / "logs" / "care_events.log"
    if not path.exists():
        return {
            "window_hours": window_hours,
            "total_replies": 0,
            "rule_hits": 0,
            "model_suggestions": 0,
            "fuzzy_suggestions": 0,
            "out_of_scope": 0,
            "escalations": 0,
            "rule_hit_rate": 0.0,
            "suggestion_rate": 0.0,
            "out_of_scope_rate": 0.0,
            "escalation_rate": 0.0,
            "intent_counts": {},
            "low_volume_intents": [],
            "alerts": ["no_events"],
        }

    cutoff = time.time() - window_hours * 3600
    total = 0
    rule_hits = model_sug = fuzzy_sug = oos = escalations = 0
    intent_counts: Dict[str, int] = {}

    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except Exception:
                    continue
                ts = float(ev.get("ts", 0))
                if ts < cutoff:
                    continue
                if ev.get("kind") != "care_reply":
                    continue
                if tenant_id is not None and str(ev.get("tenant_id") or "") != str(tenant_id):
                    continue
                total += 1
                intent = str(ev.get("intent") or "UNKNOWN")
                intent_counts[intent] = intent_counts.get(intent, 0) + 1
                src = ev.get("source")
                if src == "rule":
                    rule_hits += 1
                elif src == "model_suggestions":
                    model_sug += 1
                elif src == "fuzzy_suggestions":
                    fuzzy_sug += 1
                elif src == "out_of_scope":
                    oos += 1
                if ev.get("escalate"):
                    escalations += 1
    except Exception:
        logger.exception("failed to summarise care events")
        return {
            "window_hours": window_hours,
            "total_replies": 0,
            "rule_hits": 0,
            "model_suggestions": 0,
            "fuzzy_suggestions": 0,
            "out_of_scope": 0,
            "escalations": 0,
            "rule_hit_rate": 0.0,
            "suggestion_rate": 0.0,
            "out_of_scope_rate": 0.0,
            "escalation_rate": 0.0,
            "intent_counts": {},
            "low_volume_intents": [],
            "alerts": ["error"],
        }

    if total == 0:
        return {
            "window_hours": window_hours,
            "total_replies": 0,
            "rule_hits": 0,
            "model_suggestions": 0,
            "fuzzy_suggestions": 0,
            "out_of_scope": 0,
            "escalations": 0,
            "rule_hit_rate": 0.0,
            "suggestion_rate": 0.0,
            "out_of_scope_rate": 0.0,
            "escalation_rate": 0.0,
            "intent_counts": intent_counts,
            "low_volume_intents": [],
            "alerts": [],
        }

    suggestion_total = model_sug + fuzzy_sug
    rule_hit_rate = rule_hits / total
    suggestion_rate = suggestion_total / total
    out_of_scope_rate = oos / total
    escalation_rate = escalations / total

    # Heuristic alerts; you can tune these thresholds per bank.
    alerts: List[str] = []
    if out_of_scope_rate > 0.3:
        alerts.append("high_out_of_scope_rate")
    if escalation_rate > 0.5:
        alerts.append("high_escalation_rate")

    # Any known intent that saw 0 traffic in the window might indicate a config issue.
    low_volume_intents: List[str] = []
    for r in _CARE_INTENTS:
        intent_id = (r.get("id") or "").strip()
        if not intent_id:
            continue
        if intent_counts.get(intent_id, 0) == 0:
            low_volume_intents.append(intent_id)

    return {
        "window_hours": window_hours,
        "total_replies": total,
        "rule_hits": rule_hits,
        "model_suggestions": model_sug,
        "fuzzy_suggestions": fuzzy_sug,
        "out_of_scope": oos,
        "escalations": escalations,
        "rule_hit_rate": round(rule_hit_rate, 4),
        "suggestion_rate": round(suggestion_rate, 4),
        "out_of_scope_rate": round(out_of_scope_rate, 4),
        "escalation_rate": round(escalation_rate, 4),
        "intent_counts": intent_counts,
        "low_volume_intents": low_volume_intents,
        "alerts": alerts,
    }


def _build_suggestion_index(intents: List[Dict]) -> List[Dict[str, str]]:
    """Flatten all phrases from rules into a suggestion index."""
    index: List[Dict[str, str]] = []
    for r in intents:
        intent_id = (r.get("id") or "").strip()
        if not intent_id:
            continue
        for p in r.get("phrases") or []:
            phrase = (p or "").strip()
            if phrase:
                index.append({"phrase": phrase, "intent": intent_id})
    return index


_SUGGESTION_INDEX: List[Dict[str, str]] = _build_suggestion_index(_CARE_INTENTS)


def _phrases_for_intent(intent_id: str) -> List[str]:
    phrases: List[str] = []
    for r in _CARE_INTENTS:
        if (r.get("id") or "").strip() == intent_id:
            for p in r.get("phrases") or []:
                text = (p or "").strip()
                if text:
                    phrases.append(text)
    return phrases


def _corroboration_tokens(s: str) -> List[str]:
    return [w for w in re.findall(r"[a-z0-9]+", (s or "").lower()) if len(w) > 2]


def _build_intent_idf(intents: List[Dict[str, Any]]) -> Tuple[Dict[str, float], Dict[str, set]]:
    """Inverse document frequency of each token, treating one intent as one document.

    A token shared with many intents ("what", "how", "account") is not evidence for any of
    them; a token carried by one or two ("complaint", "stolen", "dispute") is strong evidence.
    """
    doc_freq: Counter = Counter()
    vocab: Dict[str, set] = {}
    for r in intents:
        intent_id = (r.get("id") or "").strip()
        if not intent_id:
            continue
        words: set = set()
        for p in r.get("phrases") or []:
            words.update(_corroboration_tokens(p))
        vocab[intent_id] = words
        for w in words:
            doc_freq[w] += 1
    n = max(1, len(vocab))
    idf = {w: math.log(n / c) for w, c in doc_freq.items() if c}
    return idf, vocab


_INTENT_IDF, _INTENT_VOCAB = _build_intent_idf(_CARE_INTENTS)

# Built once at import: scoring needs the IDF of every token across every intent, and that
# only changes when the intent sheets change (which requires a restart anyway).
_ROUTING_INDEX = care_routing.build_index(_CARE_INTENTS)


def _route_intent(user_message: str) -> care_routing.RouteDecision:
    return care_routing.route(user_message, _ROUTING_INDEX)


# A readable label per intent, for offering the customer a choice. The intent id is an
# internal token ("BALANCE_INQUIRY") and the raw phrases are training data, so neither is fit
# to show — "share my otp" appearing as a suggested action is how the old fallback read.
_INTENT_LABELS: Dict[str, str] = {
    "BALANCE_INQUIRY": "Check my balance",
    "TRANSACTION_HISTORY": "Show my transactions",
    "FRAUD_DISPUTE": "Report a payment I don't recognise",
    "CARD_BLOCK": "Block my card",
    "PIN_RESET": "Reset my PIN",
    "ACCOUNT_LOCKED": "My account is locked",
    "SECURITY_GUIDANCE": "Advice on scams and staying safe",
    "BRANCH_ATM": "Find a branch or ATM",
    "COMPLAINT": "Make a complaint",
    "CONTACT_SUPPORT": "Contact support",
    "HUMAN_ESCALATION": "Talk to a human agent",
    "STATEMENT_REQUEST": "Get a statement",
    "CARD_REPLACEMENT": "Replace my card",
    "NEW_ACCOUNT": "Open a new account",
    "ACCOUNT_CLOSURE": "Close my account",
    "MORTGAGE": "Ask about a mortgage",
    "LOAN_APPLICATION": "Ask about a loan",
    "INVESTMENTS": "Ask about investments",
    "OVERDRAFT": "Ask about an overdraft",
    "CHEQUE_BOOK": "Order a cheque book",
    "STANDING_ORDER": "Standing orders and direct debits",
    "INTERNATIONAL_TRANSFER": "Send money abroad",
    "EXCHANGE_RATE": "Exchange rates",
    "FEES_CHARGES": "Fees and charges",
    "MOBILE_APP_HELP": "Help with the app",
}


def _intent_label(intent_id: str) -> str:
    """Human-readable name for an intent, falling back to a de-underscored id."""
    if intent_id in _INTENT_LABELS:
        return _INTENT_LABELS[intent_id]
    return intent_id.replace("_", " ").capitalize()

# The classifier's negative class, trained from app/ml/data/out_of_scope_examples.txt.
OUT_OF_SCOPE_INTENT = "OUT_OF_SCOPE"

# A model-resolved intent is served as a real answer only when the message and that intent's
# phrases share a token this distinctive. Measured over the 220 labelled phrases in the
# training sheet: at 2.5 the gate passes 135/135 of the classifier's correct predictions and
# blocks 69 of its 85 wrong ones, and every off-topic probe tested scores at or below 0.95
# because all it shares is "what"/"how". Below the bar we fall through to "Did you mean…".
_CORROBORATION_MIN_IDF = 2.5

# Corroboration alone was not enough. A single distinctive word clears the IDF bar, so the
# classifier's guess was being served no matter how unsure it was — measured, these were all
# answered confidently at 15-22% confidence:
#
#   "Show transfers to John"      -> SECURITY_GUIDANCE   conf 0.15  (shared: transfer)
#   "Show my portfolio"           -> TRANSACTION_HISTORY conf 0.17  (shared: portfolio-ish)
#   "Calculate monthly repayment" -> TRANSACTION_HISTORY conf 0.20  (shared: monthly)
#   "How much did I spend on fuel"-> TRANSACTION_HISTORY conf 0.22  (shared: spend)
#
# The customer asking about a loan repayment got a list of recent transactions; the one asking
# about transfers got phishing advice. The two signals are only worth anything together: the
# message must share a distinctive word with the intent AND the classifier must actually
# believe it.
#
# Measured separation on the probe set:
#   should answer : 0.27 (loan eligibility), 0.42, 0.49, 0.72, 0.76
#   should abstain: 0.15, 0.17, 0.20, 0.22, 0.24  ... and 0.97
#
# 0.25 is the only value admitting the lowest good case (0.27) while excluding the highest bad
# one (0.24). That is a two-point margin on a twelve-example sample — a reasonable line, not a
# robust one. It will move as the intent sheet grows; re-measure before trusting it.
#
# Note the 0.97: "Replace my card" is predicted CARD_BLOCK almost certainly, and wrongly. No
# confidence threshold can catch that, which is precisely the point — this gate strips the
# low-confidence noise and the topic-intruder test and router handle the rest. Confidence was
# never going to be sufficient alone.
# A keyword hit stays exempt — that is direct lexical evidence, not a probability.
_CLASSIFIER_MIN_CONFIDENCE = 0.25


def _intent_corroboration(message: str, intent_id: str) -> float:
    """Highest IDF among tokens the message shares with the intent's phrases."""
    shared = set(_corroboration_tokens(message)) & _INTENT_VOCAB.get(intent_id, set())
    return max((_INTENT_IDF.get(w, 0.0) for w in shared), default=0.0)


def _topic_intruder(message: str, intent_id: str) -> str | None:
    """A distinctive word in the message that this intent knows nothing about.

    Corroboration asks "does the message share a strong word with this intent?" and that is
    not the same question as "is the message about this intent". "What's my loan balance?"
    shares *balance* with BALANCE_INQUIRY at IDF 3.43 and the classifier backs it at 0.70
    confidence — so both existing tests pass and the customer is quoted their current-account
    balance in answer to a question about a loan.

    The word that settles it is the one nobody looked at: *loan*, IDF 3.43, absent from
    BALANCE_INQUIRY's entire vocabulary. A message carrying a distinctive term the intent has
    never seen is about something else, however much of the rest lines up.

    The word must be one the corpus KNOWS and files under some other intent. A word appearing
    in no intent at all is not evidence of anything — treating unknowns as intruders blocked
    "Am I eligible for a loan?" from reaching LOAN_APPLICATION, because "eligible" simply is
    not in the phrase sheet. Absence from the whole corpus means we have no opinion; presence
    in a *different* intent is a positive signal that the message is about that other thing.
    """
    if not intent_id:
        return None
    vocab = _ROUTING_INDEX.vocab.get(intent_id, set())
    if not vocab:
        return None
    for token in sorted(care_routing.content_tokens(message)):
        if token in vocab:
            continue
        idf = _ROUTING_INDEX.idf.get(token)
        if idf is None:
            continue  # unknown word — no opinion
        if idf >= _CORROBORATION_MIN_IDF:
            return token
    return None


def _load_general_chat() -> List[Dict[str, str]]:
    path = Path(__file__).resolve().parent.parent / "ml" / "data" / "general_chat.json"
    if not path.exists():
        return []
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


GENERAL_CHAT: List[Dict[str, str]] = _load_general_chat()

_CARE_INTENT_MODEL: Any = None
_CARE_INTENT_MODEL_BY_ARTIFACT: Dict[str, Any] = {}


def _resolve_care_artifact_model_path(model_artifact_uri: str | None) -> Path:
    if model_artifact_uri:
        p = fetch_artifact_uri_to_local_path(model_artifact_uri)
        if p is None:
            # unresolved remote URI; preserve existing behavior by returning a missing path.
            return Path("/nonexistent/care_intent_model.joblib")
        if p.is_dir():
            return p / "care_intent_model.joblib"
        return p
    return resolve_default_care_intent_joblib_path()


def _load_care_intent_model(model_artifact_uri: str | None = None) -> Any:
    global _CARE_INTENT_MODEL
    if not model_artifact_uri and _CARE_INTENT_MODEL is not None:
        return _CARE_INTENT_MODEL
    path = _resolve_care_artifact_model_path(model_artifact_uri)
    if model_artifact_uri:
        cached = _CARE_INTENT_MODEL_BY_ARTIFACT.get(str(path))
        if cached is not None:
            return cached
    if not path.exists():
        return None
    try:
        import joblib
        model = joblib.load(path)
        if model_artifact_uri:
            _CARE_INTENT_MODEL_BY_ARTIFACT[str(path)] = model
            return model
        _CARE_INTENT_MODEL = model
        return _CARE_INTENT_MODEL
    except Exception:
        return None


def _predict_intent_from_model(message: str, model_artifact_uri: str | None = None) -> Tuple[str | None, float]:
    """Returns (intent, confidence) or (None, 0) if no model or low confidence."""
    model = _load_care_intent_model(model_artifact_uri=model_artifact_uri)
    if model is None:
        return None, 0.0
    pipeline = model.get("pipeline")
    le = model.get("label_encoder")
    if not pipeline or not le:
        return None, 0.0
    try:
        pred = pipeline.predict([message])
        proba = pipeline.predict_proba([message])[0]
        idx = int(pred[0])
        conf = float(proba[idx])
        intent = str(le.inverse_transform([idx])[0])
        return intent, conf
    except Exception:
        pass
    return None, 0.0


async def _get_recent_messages(
    db: AsyncSession,
    session_id: uuid.UUID,
    limit: int = 20,
) -> List[Dict[str, str]]:
    """The last ``limit`` turns of one chat session, oldest first.

    Read newest-first with a LIMIT (so the database does not sort the whole conversation) and
    reversed in memory, because every caller wants chronological order: the LLM prompt builder
    replays them in sequence, and `_rule_based_reply` scans backwards for the last assistant
    turn.
    """
    result = await db.execute(
        select(ChatMessage)
        .where(ChatMessage.session_id == session_id)
        .order_by(ChatMessage.created_at.desc())
        .limit(max(1, limit))
    )
    rows = list(result.scalars().all())
    rows.reverse()
    return [{"role": m.role, "content": m.content or ""} for m in rows]


async def _get_recent_messages_by_customer(
    db: AsyncSession,
    bank: TenantBank,
    customer: Customer,
    limit: int = 20,
) -> List[Dict[str, str]]:
    """The customer's recent turns across all of their sessions, oldest first.

    Continuity follows the person, not the session id: the mobile app mints a new session on
    every launch, so scoping history to one session would make the assistant forget a
    conversation from a minute earlier. Scoped by tenant as well as customer so history can
    never cross a bank boundary.
    """
    result = await db.execute(
        select(ChatMessage)
        .join(ChatSession, ChatMessage.session_id == ChatSession.id)
        .where(
            ChatSession.tenant_id == bank.id,
            ChatSession.customer_id == customer.id,
        )
        .order_by(ChatMessage.created_at.desc())
        .limit(max(1, limit))
    )
    rows = list(result.scalars().all())
    rows.reverse()
    return [{"role": m.role, "content": m.content or ""} for m in rows]


# How many of the tenant's chunks to pull before ranking. Ranking happens in Python, so this
# bounds the work per turn; a tenant with more chunks than this ranks only the most recent.
_KB_CANDIDATE_LIMIT = 500

# How many topics the "what have you published?" menu lists. Comfortably above a normal
# bank's corpus, because a menu that hides entries is worse than a long one: the customer
# reads it as the full list of what can be asked.
_KB_TOPIC_LIMIT = 24


async def _retrieve_knowledge_chunks(
    db: AsyncSession,
    bank: TenantBank,
    message: str,
    top_k: int = 4,
) -> List[KnowledgeChunk]:
    """The tenant's knowledge chunks most relevant to *this* message.

    It used to take the newest four and ignore the message entirely — the ``message``
    argument was accepted and never read. Whatever had been uploaded last was appended to
    replies as though it answered the question, so a paragraph about card fees could be
    attached to a question about a locked account, with nothing in the output to show the
    two were unrelated.

    Now the message is embedded and compared against the chunks' stored embeddings, and
    anything that is not actually similar is left out. Returning nothing is a valid and
    common answer: most questions have no relevant policy text, and appending an irrelevant
    one is worse than appending none.
    """
    result = await db.execute(
        select(KnowledgeChunk)
        .where(KnowledgeChunk.tenant_id == bank.id)
        .order_by(KnowledgeChunk.created_at.desc())
        .limit(_KB_CANDIDATE_LIMIT)
    )
    candidates = list(result.scalars().all())
    # No knowledge base configured — the common case today. Return before loading the
    # encoder so a tenant without documents pays nothing for this feature.
    if not candidates:
        _log_care_event({"kind": "care_kb_retrieval", "candidates": 0, "matched": 0,
                         "reason": "no_chunks"})
        return []

    from app.services.knowledge_search import embedder_status, rank_by_similarity

    # On a worker thread, not the event loop. The first call here loads the sentence-transformer
    # (torch, a few hundred MB) and encodes, which is slow and holds the GIL in long stretches.
    # Run inline it froze the whole process on a memory-tight machine: health checks timed out
    # and every other request — fraud scoring included — queued behind one chat message while
    # the model paged in. Same reasoning as the LLM calls in handle_chat.
    ranked = await asyncio.to_thread(rank_by_similarity, message, candidates, top_k)

    # Nothing matched. Before giving up, look the question up in the corpus's own words: the
    # customer said "transact", every document says "transfer" or "payment", and the answer was
    # sitting at 0.312 against a 0.45 threshold. Only on a miss, so the common path — where the
    # first lookup works — pays nothing for it, and only when there is something to search.
    if not ranked and settings.care_llm_enabled:
        from app.services.care_grounding import expand_query

        for variant in await asyncio.to_thread(expand_query, message):
            ranked = await asyncio.to_thread(rank_by_similarity, variant, candidates, top_k)
            if ranked:
                _log_care_event(
                    {"kind": "care_kb_expansion", "original": (message or "")[:80],
                     "matched_on": variant[:80], "matched": len(ranked)}
                )
                break
    # Recorded as a care event, not via ``logger``. This module's logger is a bare
    # logging.getLogger with no handler on the root logger under uvicorn, so every INFO line
    # here was discarded — and because a missing encoder degrades silently to "no relevant
    # policy", a knowledge base that had switched itself off looked exactly like one with
    # nothing to say. That cost an afternoon; the event log is the sink that is actually read.
    _log_care_event(
        {
            "kind": "care_kb_retrieval",
            "candidates": len(candidates),
            "matched": len(ranked),
            # Anything other than "loaded" means retrieval cannot work at all right now, which
            # is a very different fault from "nothing scored above the threshold" — and the
            # value says which: unavailable / exhausted / cooling / pending. Reported via
            # embedder_status() rather than get_embedder(), because under the bounded retry
            # asking the loader is not free: it can spend an attempt and block on a load.
            "embedder": embedder_status(),
            "message": (message or "")[:80],
        }
    )
    logger.info(
        "care_kb_retrieval: candidates=%d matched=%d", len(candidates), len(ranked)
    )
    return ranked


# "Tell me about the bank" — about the institution, not about the customer's account.
#
# Written in post-_normalize_phrase form: bare articles are dropped, so "tell me about the
# bank" arrives here as "tell me about bank". Spelling these naturally would mean they never
# match — the same trap documented on _CAPABILITY_QUESTION_PATTERNS, and it caught this list
# too on the first pass.
_BANK_INFO_QUESTION_PATTERNS = (
    "tell me about bank",
    "tell me about this bank",
    "tell me about your bank",
    "tell me more about bank",
    "about this bank",
    "what is this bank",
    "what does this bank do",
    "what does bank do",
    "what does this bank offer",
    "what does bank offer",
    "what do you offer",
    "what services do you offer",
    "what services does bank",
    "what services does this bank",
    "what products do you offer",
    "what products does bank",
    "tell me about your services",
    "tell me about company",
    "who do you work for",
    "what bank is this",
    "which bank is this",
    "what bank are you",
)


# "What do you offer" is compositional, not a fixed phrase. The literal list above covers the
# identity questions, where the wording really is formulaic, but a customer asking what the
# bank sells writes it a dozen ways — "tell me some of the bank products", "what are your
# products", "list your services" — and the list missed the first of those in the mobile app.
# It fell through to the LLM, which is correctly forbidden from describing the bank, so the
# customer got a flat refusal to a perfectly ordinary question.
# "offer" rather than "offering" so it also catches "what does this bank offer" / "what can you
# offer" — those sat in the literal list above and were being answered as identity questions.
_OFFERING_NOUNS = ("product", "service", "offer")
# A question or a request to list, so a statement that merely contains the noun doesn't match.
_OFFERING_FRAMES = (
    "what",
    "which",
    "tell me",
    "list",
    "show me",
    "do you have",
    "do you offer",
)
# The same nouns used for something else entirely. "customer service" is a department to be put
# through to, not a catalogue to be described, and anything about the customer's own
# arrangements belongs to the account handlers rather than here.
_OFFERING_EXCLUSIONS = (
    "customer service",
    "customer care",
    "my ",
    "i have",
    "complain",
    "talk to",
    "speak to",
)


def _bank_info_question_kind(user_message: str) -> str | None:
    """``"offering"``, ``"identity"``, or None if this isn't a question about the bank.

    The two need different answers, and the difference is not which list matched — several
    offering questions ("what services do you offer") are spelled out in the identity list.
    What separates them is whether the customer is asking *what the bank sells*, so that is
    what this tests. Answering an offering question with the identity reply is how a list of
    policy documents came to be presented as a product catalogue.
    """
    t = _normalize_phrase(user_message)
    if not t:
        return None
    if not any(x in t for x in _OFFERING_EXCLUSIONS) and (
        any(n in t for n in _OFFERING_NOUNS) and any(f in t for f in _OFFERING_FRAMES)
    ):
        return "offering"
    if any(p in t for p in _BANK_INFO_QUESTION_PATTERNS):
        return "identity"
    return None


def _wants_bank_info(user_message: str) -> bool:
    return _bank_info_question_kind(user_message) is not None


async def _bank_info_reply(
    db: AsyncSession,
    bank: TenantBank,
    message: str,
    kind: str = "identity",
) -> str:
    """Answer a question about the bank itself from the bank's own uploaded documents.

    This exists because the alternative is worse in a specific way. A question about the
    institution used to fall through to general chat, where Mistral answered from training
    data about whichever real-world bank shares the tenant's name — it replied "Yes, I'm
    familiar with FNB" and then, correctly bound by the safety rules, refused to expand. So
    the customer got a confident claim followed by a refusal, and neither came from the bank.

    Grounded strictly on the tenant's own knowledge chunks: what the bank uploaded is the only
    thing quoted. A bank that has uploaded nothing gets an honest "I can't speak to that"
    rather than a generated description of itself, which is the whole point — an assistant
    inventing its employer's products is a compliance problem, not a rough edge.
    """
    bank_name = (bank.tone_config or {}).get("bank_name") or "your bank"

    # An offering question is not always open-ended — "do you offer student accounts" names the
    # thing it is asking about, and ranking answers that far better than a menu does. Tried first,
    # and only for offering questions: an identity question ("tell me about the bank") names no
    # topic, so ranking it returns an arbitrary chunk, which is the mistake documented below.
    if kind == "offering":
        ranked = await _retrieve_knowledge_chunks(db, bank, message, top_k=2)
        passage = _rag_snippet(ranked)
        if passage:
            _log_care_event(
                {"kind": "care_reply", "source": "bank_info_product_match",
                 "intent": "BANK_INFO", "question_kind": kind}
            )
            set_turn_actions(["What else do you offer?", "Talk to agent"])
            return (
                f"Here's what {bank_name} publishes on that:\n\n{passage}\n\n"
                "If that doesn't cover it, I can connect you with a human agent."
            )

    # Deliberately NOT similarity-ranked. This branch only ever sees the open-ended question
    # ("tell me about the bank"), which names no topic, so ranking returns whichever chunk is
    # arbitrarily nearest — the first version answered "tell me about the bank" with the
    # fraud-prevention policy, which is grounded but not an answer. A specific question
    # ("what are your overdraft charges") never reaches here; it goes through the normal
    # intent path where ranking is exactly right.
    #
    # So the honest answer to an open question is the table of contents: what this bank has
    # actually documented, letting the customer pick.
    result = await db.execute(
        select(KnowledgeChunk)
        .where(KnowledgeChunk.tenant_id == bank.id)
        # Document order, not newest-first: a menu is read top to bottom, and the person who wrote
        # the document chose the sequence (everyday accounts before business banking). Ordering by
        # created_at reversed it, so a personal customer's list opened on business banking.
        .order_by(KnowledgeChunk.document_name, KnowledgeChunk.chunk_index)
        .limit(_KB_CANDIDATE_LIMIT)
    )
    chunks = list(result.scalars().all())

    # Whether this tenant has actually published product material decides what the offering reply
    # is allowed to claim. Ingested product documents are categorised "product" (see
    # scripts/seed_fnb_products_kb.py); everything else is policy and procedure.
    product_chunks = [c for c in chunks if (c.category or "").strip().lower() == "product"]
    if kind == "offering" and product_chunks:
        # Only these, and only their headings: the customer asked what the bank offers, so a menu
        # padded out with dispute and dormancy policies answers a question they did not ask.
        chunks = product_chunks

    if chunks:
        topics: List[str] = []
        for kc in chunks:
            text = " ".join((kc.content or "").split())
            if not text:
                continue
            # Chunks are written with a heading sentence first ("Overdraft charges. An
            # arranged overdraft is..."), so the leading sentence is the topic name.
            head = text.split(".", 1)[0].strip()
            if 3 <= len(head) <= 80 and head not in topics:
                topics.append(head)
            # This is a menu, so it has to be the whole menu. The cap was 8 against a knowledge
            # base of 10, and because the query is newest-first, the two it silently dropped were
            # Overdraft charges and Lost or stolen cards — the best-answered topic in the corpus
            # and the most urgent one. The reply then said "ask about any of those" about a list
            # that was missing them, and which two vanished depended on upload order.
            if len(topics) >= _KB_TOPIC_LIMIT:
                break
        # Only ever reached by a tenant with a genuinely large knowledge base; say so rather than
        # let the list end as though it were complete.
        truncated = max(0, len(chunks) - len(topics))

        if topics:
            # What these topics ARE has to be stated before they are listed, and it depends on
            # the question. Asked "what are some of the bank products", the identity wording
            # ("here's our published information on these") reads as though fraud prevention,
            # dormant accounts and branch hours are the product range. A customer would take
            # that as the catalogue — which is a compliance problem, not a wording nit, and a
            # worse failure than the refusal this branch was built to replace. So an offering
            # question is told plainly that the product list isn't here, and the topics are
            # offered as what they actually are: published guidance.
            if kind == "offering" and product_chunks:
                # Said plainly, because it is now true: the range is published and quotable. The
                # previous wording — "I don't have our product range here" — survived the day the
                # products document was ingested and became a flat contradiction of the list
                # printed directly beneath it.
                parts = [
                    f"Here's what {bank_name} offers. Ask about any of these and I'll quote our "
                    "published wording exactly:",
                    "",
                ]
            elif kind == "offering":
                parts = [
                    f"I don't have {bank_name}'s product range here, and I won't guess at what "
                    "we sell — a human agent can take you through the accounts, cards and "
                    "loans actually available to you.",
                    "",
                    "What I do have is our published guidance on these:",
                    "",
                ]
            else:
                parts = [
                    f"I'm {bank_name}'s assistant. I can't describe the bank itself, but we have "
                    "published information on these:",
                    "",
                ]
            parts += [f"• {t}" for t in topics]
            if truncated:
                parts.append(f"• …and {truncated} more")
            parts += [
                "",
                "I can also put you through to a human agent for anything I don't have."
                if (kind == "offering" and product_chunks)
                else "Ask about any of those and I'll quote our published wording exactly — or I "
                "can connect you with a human agent for anything else.",
            ]
            _log_care_event(
                {"kind": "care_reply", "source": "bank_info_kb", "intent": "BANK_INFO",
                 "topics": len(topics), "question_kind": kind}
            )
            # The reply says "ask about any of these", so the chips are the first few of them —
            # a tap then goes straight into the ranked lookup that quotes the published wording.
            set_turn_actions([f"Tell me about {t}" for t in topics[:3]] + ["Talk to agent"])
            return "\n".join(parts)

    _log_care_event(
        {"kind": "care_reply", "source": "bank_info_no_kb", "intent": "BANK_INFO"}
    )
    return (
        f"I'm {bank_name}'s assistant, but I can't speak to what the bank is or what it "
        "offers — I'd only be guessing, and I won't do that about your bank.\n\n"
        "What I can do is your account: your balance, transactions for any period, anything "
        "our fraud checks flagged, a PDF statement, or blocking a card. I can also connect "
        "you with a human agent who can tell you about our products."
    )


def _is_escalation_confirmation(text: str, last_assistant: str) -> bool:
    """Detect a short, explicit 'yes, escalate me' reply after an escalation offer."""
    if not last_assistant:
        return False
    la = last_assistant.lower()
    is_offer = (
        "escalate" in la
        or "human agent" in la
        or "human adviser" in la
        or ("reply" in la and "yes" in la and ("connect" in la or "agent" in la or "adviser" in la or "human" in la))
    )
    if not is_offer:
        return False
    msg = text.lower().strip()
    if not msg or len(msg) > 25:
        return False
    explicit = {
        "yes",
        "yes please",
        "yes, please",
        "ok",
        "okay",
        "ok please",
        "sure",
        "please do",
        "do it",
        "connect me",
        "connect me to an agent",
        "connect me to a human",
        "talk to agent",
        "talk to a human",
    }
    return msg in explicit


def _build_llm_prompt(
    bank: TenantBank,
    user_message: str,
    customer_ctx: Dict[str, Any],
    knowledge_chunks: List[KnowledgeChunk],
) -> str:
    tone_cfg = bank.tone_config or {}
    tone = tone_cfg.get("tone", "friendly, clear, professional")
    voice = tone_cfg.get("voice", "speak as the bank's virtual assistant")

    kb_parts = [f"- ({kc.category or 'general'}) {kc.content[:400]}" for kc in knowledge_chunks]
    kb_text = "\n".join(kb_parts) if kb_parts else "No specific knowledge base entries were found."

    customer_text = "No customer context was found for this identifier."
    if customer_ctx.get("has_customer"):
        recent = customer_ctx.get("recent_transactions") or []
        lines = []
        for t in recent[:5]:
            lines.append(
                f"{t['timestamp']} — {t['amount']} {t['currency']} at {t.get('merchant') or 'merchant'} "
                f"({t.get('category') or 'N/A'}) via {t.get('channel') or 'N/A'} [{t['status']}]"
            )
        tx_block = "\n".join(lines) if lines else "No recent transactions recorded."
        customer_text = (
            f"Customer external id: {customer_ctx.get('customer_external_id')}\n"
            f"Risk score: {customer_ctx.get('risk_score')}, "
            f"accounts: {customer_ctx.get('account_count')}, "
            f"flagged: {customer_ctx.get('is_flagged')}\n"
            f"Recent transactions:\n{tx_block}"
        )

    return f"""
You are a customer care assistant for bank "{bank.name}" in country {bank.country_code}.
Tone: {tone}. Instructions: {voice}.

You MUST:
- Use only the information given below about the customer and bank.
- If you do not know something, say you don't know and suggest contacting human support.
- Never invent account balances, card numbers, or transaction IDs.

Customer context:
{customer_text}

Bank / product knowledge:
{kb_text}

User message:
\"\"\"{user_message}\"\"\"

Answer as a conversational customer-care agent. Be concise but helpful.
"""


def _rag_snippet(chunks: List[KnowledgeChunk], max_len: int = 600) -> str:
    """The most relevant passage, cut at a sentence rather than mid-word.

    The old limit was 200 characters with a hard slice, which on a real policy paragraph
    landed inside a sentence — the customer was shown "an unarranged overdraft attracts a
    flat fee of 25 cedis plus 2 percent monthly int..." and had to ask again. Chunks are
    capped at 700 characters when they are created, so 600 keeps almost every passage whole
    and the trim below ends the rest on a full stop.
    """
    if not chunks:
        return ""
    first = (chunks[0].content or "").strip()
    if not first:
        return ""
    if len(first) <= max_len:
        return first
    window = first[:max_len]
    cut = max(window.rfind(". "), window.rfind("! "), window.rfind("? "))
    # Only honour a sentence break in the back half; an early one would throw away most of
    # the answer to gain a tidy ending.
    if cut > max_len // 2:
        return window[: cut + 1]
    space = window.rfind(" ")
    return (window[:space] if space > 0 else window).rstrip() + "…"


def _tx_context_line(customer_ctx: Dict[str, Any], max_items: int = 2) -> str:
    recent = customer_ctx.get("recent_transactions") or []
    if not recent:
        return ""
    lines = []
    for t in recent[:max_items]:
        amt = t.get("amount", 0)
        curr = t.get("currency", "")
        merchant = t.get("merchant") or "merchant"
        lines.append(f"{amt} {curr} at {merchant}")
    return "Your recent activity includes: " + "; ".join(lines) + ". "


def _rule_based_reply(
    user_message: str,
    customer_ctx: Dict[str, Any],
    history: List[Dict[str, str]],
    chunks: List[KnowledgeChunk],
    support_contact: Dict[str, str] | None = None,
    closing_message: str | None = None,
    max_suggestions: int = 5,
    model_artifact_uri: str | None = None,
) -> Tuple[str, str, List[str], bool]:
    text = user_message.lower().strip()
    has_customer = customer_ctx.get("has_customer", False)
    recent = customer_ctx.get("recent_transactions") or []
    kb = _rag_snippet(chunks)
    tx_line = _tx_context_line(customer_ctx, max_items=2) if recent else ""

    last_assistant = ""
    if history:
        for m in reversed(history):
            if m.get("role") == "assistant":
                last_assistant = (m.get("content") or "").lower()
                break

    # If the previous turn showed a "Did you mean" list and the user did NOT
    # pick one of the suggested phrases, log it so we can mine new training data.
    if last_assistant.startswith("i'm not sure i understood that. did you mean one of these?"):
        prev_suggestions: List[str] = []
        for line in last_assistant.splitlines()[1:]:
            line = line.strip()
            if line.startswith("- "):
                prev_suggestions.append(line[2:].strip())
        norm_msg = _normalize_phrase(user_message)
        picked = any(_normalize_phrase(s) == norm_msg for s in prev_suggestions)
        if not picked:
            _log_care_event(
                {
                    "kind": "did_you_mean_not_accepted",
                    "user_message": user_message,
                    "suggestions": prev_suggestions,
                    "has_customer": has_customer,
                }
            )

    if _is_escalation_confirmation(user_message, last_assistant):
        reply = "I've escalated this to a human agent. Please stay on this channel; someone will be with you shortly."
        actions = INTENT_ACTIONS.get("HUMAN_ESCALATION", OUT_OF_SCOPE_ACTIONS)
        _log_care_event(
            {
                "kind": "care_reply",
                "source": "escalation_confirmation",
                "intent": "HUMAN_ESCALATION",
                "escalate": True,
                "user_message": user_message,
                "has_customer": has_customer,
            }
        )
        return reply, "HUMAN_ESCALATION", actions, True

    # Short acknowledgements and closing
    if len(text) <= 25 and "thank" in text:
        reply = "You're welcome! Is there anything else I can help you with?"
        _log_care_event(
            {
                "kind": "care_reply",
                "source": "thanks",
                "intent": "GENERAL_SUPPORT",
                "escalate": False,
                "user_message": user_message,
                "has_customer": has_customer,
            }
        )
        return reply, "GENERAL_SUPPORT", INTENT_ACTIONS["GENERAL_SUPPORT"], False

    if last_assistant and "anything else" in last_assistant and len(text) <= 30:
        decline = text in ("no", "nope", "nah", "nothing", "that's all", "that's it", "no thanks", "no thank you", "im good", "i'm good", "all good", "we're good", "we are good")
        if decline:
            msg = (closing_message or "").strip() or "Thank you for banking with First National Bank, hopefully to see you soon."
            _log_care_event(
                {
                    "kind": "care_reply",
                    "source": "closing",
                    "intent": "GENERAL_SUPPORT",
                    "escalate": False,
                    "user_message": user_message,
                    "has_customer": has_customer,
                }
            )
            return msg, "GENERAL_SUPPORT", INTENT_ACTIONS["GENERAL_SUPPORT"], False

    # Handle certain tappable chips explicitly so they don't fall into 'Did you mean'
    sa_intent = _intent_for_suggested_action(user_message)
    if sa_intent == "HUMAN_ESCALATION":
        # If we've already escalated, just reassure the user.
        if last_assistant and "escalated this to a human agent" in last_assistant:
            reply = "You're already in the right place. A human agent will reply on this channel as soon as they're available."
            actions = INTENT_ACTIONS.get("HUMAN_ESCALATION", OUT_OF_SCOPE_ACTIONS)
            _log_care_event(
                {
                    "kind": "care_reply",
                    "source": "suggested_action",
                    "intent": "HUMAN_ESCALATION",
                    "escalate": True,
                    "user_message": user_message,
                    "has_customer": has_customer,
                    "matched": "stay on channel / talk to agent",
                }
            )
            return reply, "HUMAN_ESCALATION", actions, True
        # Otherwise, reuse HUMAN_ESCALATION rule to offer escalation.
        rule = next((r for r in _CARE_INTENTS if (r.get("id") or "").strip() == "HUMAN_ESCALATION"), None)
        if rule is not None:
            reply = (rule.get("response") or "").strip()
            actions = INTENT_ACTIONS.get("HUMAN_ESCALATION", OUT_OF_SCOPE_ACTIONS)
            _log_care_event(
                {
                    "kind": "care_reply",
                    "source": "suggested_action",
                    "intent": "HUMAN_ESCALATION",
                    "escalate": False,
                    "user_message": user_message,
                    "has_customer": has_customer,
                    "matched": "talk to agent",
                }
            )
            return reply, "HUMAN_ESCALATION", actions, False

    if sa_intent == "CONTACT_SUPPORT":
        # Reuse CONTACT_SUPPORT rule, if present
        rule = next((r for r in _CARE_INTENTS if (r.get("id") or "").strip() == "CONTACT_SUPPORT"), None)
        if rule is not None:
            phone = (support_contact or {}).get("phone") or (support_contact or {}).get("support_phone")
            email = (support_contact or {}).get("email") or (support_contact or {}).get("support_email")
            if phone or email:
                parts = []
                if phone:
                    parts.append(f"Phone: {phone}")
                if email:
                    parts.append(f"Email: {email}")
                reply = (rule.get("response_with_contact") or "").replace("{{contact}}", ". ".join(parts))
            else:
                reply = rule.get("response_no_contact") or ""
            actions = INTENT_ACTIONS.get("CONTACT_SUPPORT", OUT_OF_SCOPE_ACTIONS)
            _log_care_event(
                {
                    "kind": "care_reply",
                    "source": "suggested_action",
                    "intent": "CONTACT_SUPPORT",
                    "escalate": False,
                    "user_message": user_message,
                    "has_customer": has_customer,
                    "matched": "contact/call/email support",
                }
            )
            return reply, "CONTACT_SUPPORT", actions, False

    if sa_intent == "TRANSACTION_HISTORY":
        # Direct chip like "View transactions" – reuse TRANSACTION_HISTORY rule.
        rule = next((r for r in _CARE_INTENTS if (r.get("id") or "").strip() == "TRANSACTION_HISTORY"), None)
        if rule is not None:
            reply = (rule.get("response") or "").strip()
            actions = INTENT_ACTIONS.get("TRANSACTION_HISTORY", OUT_OF_SCOPE_ACTIONS)
            _log_care_event(
                {
                    "kind": "care_reply",
                    "source": "suggested_action",
                    "intent": "TRANSACTION_HISTORY",
                    "escalate": False,
                    "user_message": user_message,
                    "has_customer": has_customer,
                    "matched": "view transactions",
                }
            )
            return reply, "TRANSACTION_HISTORY", actions, False

    # Security override: avoid accidental matches like "account" -> BALANCE_INQUIRY.
    if _looks_like_security_request(user_message):
        sec_rule = next(
            (r for r in _CARE_INTENTS if (r.get("id") or "").strip() == "SECURITY_GUIDANCE"),
            None,
        )
        if sec_rule is not None:
            short_phrases = sec_rule.get("short_phrases") or []
            quick_follow = bool(short_phrases) and len(text) < 60 and any(
                (p or "").lower() in text for p in short_phrases
            )
            if quick_follow:
                reply = (sec_rule.get("short_response") or sec_rule.get("response") or "").strip()
            else:
                reply = (sec_rule.get("response") or "").strip()
            actions = INTENT_ACTIONS.get("SECURITY_GUIDANCE", OUT_OF_SCOPE_ACTIONS)
            _log_care_event(
                {
                    "kind": "care_reply",
                    "source": "security_keyword_override",
                    "intent": "SECURITY_GUIDANCE",
                    "escalate": False,
                    "user_message": user_message,
                    "has_customer": has_customer,
                    "matched": "security keywords",
                }
            )
            return reply, "SECURITY_GUIDANCE", actions, False

    for entry in GENERAL_CHAT:
        key = (entry.get("user") or "").lower().strip()
        if not key:
            continue
        if text == key or (len(text) <= 12 and key in text):
            reply = (entry.get("assistant") or "").strip()
            if reply:
                _log_care_event(
                    {
                        "kind": "care_reply",
                        "source": "general_chat",
                        "intent": "GENERAL_SUPPORT",
                        "escalate": False,
                        "user_message": user_message,
                        "has_customer": has_customer,
                        "matched": key,
                    }
                )
                return reply, "GENERAL_SUPPORT", INTENT_ACTIONS["GENERAL_SUPPORT"], False

    def _is_quick_follow(msg: str, short_phrases: List[str]) -> bool:
        if not short_phrases or len(msg) >= 60:
            return False
        return any(p in msg for p in (p.lower() for p in short_phrases))

    def _render_rule_reply(rule: Dict[str, Any], intent_id: str) -> Tuple[str, List[str]]:
        """Build the answer for an intent whose rule we have decided to serve.

        Shared by the direct phrase-match path and the model-resolved fall-through so both
        produce the same wording, contact substitution and action list for a given intent.
        """
        if intent_id == "CONTACT_SUPPORT":
            phone = (support_contact or {}).get("phone") or (support_contact or {}).get("support_phone")
            email = (support_contact or {}).get("email") or (support_contact or {}).get("support_email")
            if phone or email:
                parts = []
                if phone:
                    parts.append(f"Phone: {phone}")
                if email:
                    parts.append(f"Email: {email}")
                reply = (rule.get("response_with_contact") or "").replace("{{contact}}", ". ".join(parts))
            else:
                reply = rule.get("response_no_contact") or ""
        else:
            short_phrases = rule.get("short_phrases") or []
            if _is_quick_follow(text, short_phrases):
                reply = (rule.get("short_response") or rule.get("response") or "").strip()
            else:
                reply = (rule.get("response") or "").strip()
            if rule.get("prepend_tx_context") and tx_line:
                reply = (tx_line + reply).strip()
            # Attach the bank's own wording whenever a passage was retrieved, whatever the
            # intent. This used to depend on a per-intent `append_kb` flag that was set on
            # two of thirty-one intents, so a customer asking about opening hours had the
            # right paragraph found for them and then thrown away because BRANCH_ATM did not
            # carry the flag. The flag was standing in for relevance, and relevance is now
            # decided properly upstream: retrieval only returns a passage that is genuinely
            # about the question and returns nothing otherwise. A flag can only say "this
            # intent might benefit"; the similarity floor says "this text answers this".
            if kb:
                reply += f"\n\nFrom our published information: {kb}"
        actions = INTENT_ACTIONS.get(intent_id, OUT_OF_SCOPE_ACTIONS)

        # For sensitive intents, always make it clear that a human can help
        # and rely on explicit user confirmation before escalation.
        if intent_id in REQUIRES_HUMAN_CONFIRMATION:
            low = reply.lower()
            if "reply 'yes'" not in low and "reply \"yes\"" not in low and "talk to an agent" not in low:
                extra = " If you'd like, I can connect you to a human agent to help with this — just reply 'yes'."
                reply = (reply + " " + extra).strip()
            if "Talk to agent" not in actions:
                actions = actions + ["Talk to agent"]
        return reply, actions

    # Intent routing is delegated to care_routing, which scores by how *distinctive* the
    # shared words are rather than how many there are. The loop that used to live here ranked
    # by (shared_word_count, coverage, similarity) and so treated "account" as equal evidence
    # to "mortgage" — which is how "do you have access to my account?" was answered with the
    # account-unlock script and "can I get a mortgage?" with the human-escalation script.
    #
    # It returns three outcomes. ABSTAIN and AMBIGUOUS both decline to answer and fall through
    # to the classifier below, which is the point: declining is a correct outcome, not a
    # failure. Measured, that takes out-of-scope safety from 83/106 to 106/106.
    decision = _route_intent(user_message)
    best_rule_match = None
    if decision.outcome == care_routing.ANSWER and decision.intent_id:
        matched = decision.candidates[0]
        rule = next(
            (r for r in _CARE_INTENTS if (r.get("id") or "").strip() == decision.intent_id), None
        )
        if rule is not None:
            max_len = rule.get("max_message_len")
            if max_len is None or len(text) <= max_len:
                best_rule_match = (rule, decision.intent_id, matched.phrase)

    if best_rule_match is not None:
        rule, intent_id, matched_phrase = best_rule_match
        reply, actions = _render_rule_reply(rule, intent_id)
        _log_care_event(
            {
                "kind": "care_reply",
                "source": "rule",
                "intent": intent_id,
                "escalate": intent_id == "HUMAN_ESCALATION",
                "user_message": user_message,
                "has_customer": has_customer,
                "matched": matched_phrase,
            }
        )
        return reply, intent_id, actions, False

    # No direct rule hit: fall back to the TF‑IDF model-based intent to propose example phrases,
    # but allow strong keyword hints to override the model when obvious.
    pred_intent, pred_conf = _predict_intent_from_model(user_message, model_artifact_uri=model_artifact_uri)
    kw_intent = _keyword_intent(user_message)
    if kw_intent:
        pred_intent = kw_intent

    # OUT_OF_SCOPE is the classifier's "none of the above" verdict, so it is answered from the
    # out-of-scope copy rather than routed like a banking intent. It is exempt from the
    # corroboration test below by construction: its training examples live in
    # out_of_scope_examples.txt, not in a phrases list, so there is no phrase corpus to
    # corroborate against and the test would reject every correct prediction it makes.
    if pred_intent == OUT_OF_SCOPE_INTENT and not kw_intent:
        reply = (_CARE_OUT_OF_SCOPE.get("response") or "").strip()
        if reply:
            _log_care_event(
                {
                    "kind": "care_reply",
                    "source": "model_out_of_scope",
                    "intent": OUT_OF_SCOPE_INTENT,
                    "escalate": False,
                    "user_message": user_message,
                    "has_customer": has_customer,
                    "confidence": pred_conf,
                }
            )
            return reply, OUT_OF_SCOPE_INTENT, OUT_OF_SCOPE_ACTIONS, False

    # For a banking intent the classifier's guess is only trusted when a second, independent
    # signal agrees: the message must share a distinctive word with that intent's own phrases.
    # Confidence alone does not qualify — before OUT_OF_SCOPE existed, correct predictions ran
    # 0.19-0.72 and wrong ones 0.17-0.42, and the negative class narrows that overlap without
    # closing it. A keyword hit is lexical evidence in itself and is exempt.
    corroboration = _intent_corroboration(user_message, pred_intent) if pred_intent else 0.0
    intruder = _topic_intruder(user_message, pred_intent) if pred_intent else None
    trusted = (
        bool(pred_intent)
        and intruder is None
        and (
            bool(kw_intent)
            or (corroboration >= _CORROBORATION_MIN_IDF and pred_conf >= _CLASSIFIER_MIN_CONFIDENCE)
        )
    )
    if intruder is not None:
        logger.info(
            "care_rule_reply: rejected %s — message carries %r, absent from that intent",
            pred_intent,
            intruder,
        )

    # A trusted intent that has a real answer gets answered. Previously this path returned a
    # "Did you mean…" list even here, so a customer who wrote "I have a complaint about the
    # service" — correctly resolved to COMPLAINT — was told they had not been understood, and
    # the third return slot carried example phrases where the caller expects suggested actions.
    if trusted:
        pred_rule = next(
            (r for r in _CARE_INTENTS if (r.get("id") or "").strip() == pred_intent),
            None,
        )
        if pred_rule and (pred_rule.get("response") or "").strip():
            reply, actions = _render_rule_reply(pred_rule, pred_intent)
            _log_care_event(
                {
                    "kind": "care_reply",
                    "source": "model_intent",
                    "intent": pred_intent,
                    "escalate": False,
                    "user_message": user_message,
                    "has_customer": has_customer,
                    "confidence": pred_conf,
                    "corroboration": round(corroboration, 3),
                }
            )
            return reply, pred_intent, actions, False

    # Last chance to route before giving up. Phrase matching and the classifier have both
    # failed, so the alternative to this is "Did you mean one of these?" — which is what a
    # customer typing "someone took money from my account" was getting, or worse, the
    # statement list that phrase happened to resemble.
    #
    # Deliberately placed here rather than earlier: every message a rule or the classifier
    # could resolve has already been answered in milliseconds and never reaches a generation.
    # Off unless care_llm_intent_router_enabled is set, and a None answer leaves the code
    # below exactly as it was.
    if settings.care_llm_intent_router_enabled:
        try:
            from app.services.care_grounding import classify_intent_llm

            answerable = [
                (r.get("id") or "").strip()
                for r in _CARE_INTENTS
                if (r.get("id") or "").strip() and (r.get("response") or "").strip()
            ]
            routed = classify_intent_llm(user_message, answerable, history=history)
            if routed:
                routed_rule = next(
                    (r for r in _CARE_INTENTS if (r.get("id") or "").strip() == routed), None
                )
                if routed_rule and (routed_rule.get("response") or "").strip():
                    reply, actions = _render_rule_reply(routed_rule, routed)
                    _log_care_event(
                        {
                            "kind": "care_reply",
                            "source": "llm_intent_router",
                            "intent": routed,
                            "escalate": routed == "HUMAN_ESCALATION",
                            "user_message": user_message,
                            "has_customer": has_customer,
                            "model_intent": pred_intent,
                        }
                    )
                    return reply, routed, actions, False
        except Exception:  # noqa: BLE001 - routing is an enhancement, never a failure mode
            logger.exception("care_rule_reply: llm intent router failed; falling through")

    # The classifier had a guess but it failed the corroboration test. Offer that intent as a
    # named CATEGORY rather than listing its training phrases.
    #
    # The old behaviour re-ranked the intent's raw phrases and offered the top five verbatim,
    # which is how "what's your favourite colour" came back as "Did you mean: What's the
    # number for complaints? / what's the support number / What's the helpline number?" —
    # three spellings of one thing, none of them asked about, all of them training data
    # leaking into the customer's face. One plain-English category is more honest and more
    # useful than five near-duplicate strings.
    if pred_intent and pred_intent in _INTENT_LABELS:
        reply, actions = _abstain_reply(
            decision, customer_ctx, max_suggestions=max_suggestions, hint_intent=pred_intent
        )
        # The guess was not good enough to answer on, so it is not good enough to file the
        # turn under either: reporting it would book every off-topic message as banking
        # traffic.
        _log_care_event(
            {
                "kind": "care_reply",
                "source": "model_suggestion_category",
                "intent": "GENERAL_SUPPORT",
                "model_intent": pred_intent,
                "corroboration": round(corroboration, 3),
                "escalate": False,
                "user_message": user_message,
                "has_customer": has_customer,
                "suggestions": actions,
            }
        )
        return reply, "GENERAL_SUPPORT", actions, False

    # Nothing routed. Say so plainly and offer what this assistant can actually do, with the
    # nearest intents first.
    #
    # What this replaces: a fuzzy string search over every training phrase, which produced
    # "Did you mean: share my otp / password safety / what is phishing" in response to the
    # single word "Why". Those are training data, not offers — the customer is shown five
    # things they did not ask about and none of them answers them. Suggesting a *category the
    # router actually found near the message*, labelled in plain English, is both more honest
    # and more likely to be useful.
    reply, actions = _abstain_reply(decision, customer_ctx, max_suggestions=max_suggestions)
    _log_care_event(
        {
            "kind": "care_reply",
            "source": "abstain",
            "intent": "GENERAL_SUPPORT",
            "escalate": False,
            "user_message": user_message,
            "has_customer": has_customer,
            "route_reason": decision.reason,
            "alternatives": decision.alternatives[:5],
        }
    )
    return reply, "GENERAL_SUPPORT", actions, False


# Opening line of the abstain reply. Kept as a constant because _is_unresolved_reply matches
# on it to decide whether the LLM may answer the message as general chat — if these two ever
# drift apart, off-topic questions silently stop reaching the general-chat path.
ABSTAIN_OPENING = "That's not something I can help with here"

# Offered when the router found nothing near the message at all, so there is no "closest
# category" worth naming. Ordered by what customers actually ask for.
_DEFAULT_ABSTAIN_INTENTS = (
    "BALANCE_INQUIRY",
    "TRANSACTION_HISTORY",
    "FRAUD_DISPUTE",
    "CARD_BLOCK",
    "HUMAN_ESCALATION",
)


def _abstain_reply(
    decision: "care_routing.RouteDecision",
    customer_ctx: Dict[str, Any],
    max_suggestions: int = 5,
    hint_intent: str | None = None,
) -> Tuple[str, List[str]]:
    """Say we can't answer, then say what we can — nearest categories first.

    Two shapes, because "I didn't understand you" and "that isn't something I do" are
    different messages. When the router got close to something (AMBIGUOUS, or candidates with
    real evidence) the customer probably did ask a banking question and we offer those
    categories. When it found nothing, we don't pretend to guess.

    Returns (reply, actions); the actions double as tappable chips, and each is a label the
    router resolves back to its intent on the next turn.
    """
    nearest = [i for i in decision.alternatives if i in _INTENT_LABELS or i in INTENT_ACTIONS]
    # The classifier's rejected guess is still the single most plausible category, so it leads
    # the list even though it was not trusted enough to answer with.
    if hint_intent and hint_intent not in nearest:
        nearest.insert(0, hint_intent)
    close_call = decision.outcome == care_routing.AMBIGUOUS or bool(nearest)

    if close_call and nearest:
        picked = nearest[:max(2, min(max_suggestions, 4))]
        labels = [_intent_label(i) for i in picked]
        lead = (
            f"{ABSTAIN_OPENING} — I want to be sure I get you the right thing rather than guess.\n\n"
            "Did you mean one of these?"
        )
        body = "\n".join(f"• {lab}" for lab in labels)
        tail = (
            "\n\nIf none of those is it, tell me in your own words what you're trying to do, "
            "or say “agent” and I'll put you through to a person."
        )
        return f"{lead}\n{body}{tail}", labels + ["Talk to agent"]

    # Nothing close. State the boundary, then the concrete capabilities, using what we know
    # about this customer so the list is true for them.
    profile = (customer_ctx or {}).get("profile") or {}
    cards = profile.get("cards") or []
    can: List[str] = [
        "Check your balance",
        "Pull your transactions for any period you name",
        "Show anything our fraud checks flagged or blocked",
    ]
    if cards:
        can.append("Block or unblock one of your cards")
    can.append("Send you a PDF statement, or put you through to a human agent")

    reply = (
        f"{ABSTAIN_OPENING} — I'm your bank's assistant, so I can only help with things to do "
        "with your account.\n\n"
        "Here's what I can do for you:\n"
        + "\n".join(f"• {c}" for c in can)
        + "\n\nAsk me any of those in your own words and I'll take it from there."
    )
    actions = [_intent_label(i) for i in _DEFAULT_ABSTAIN_INTENTS[: max(3, min(max_suggestions, 5))]]
    return reply, actions


def _is_unresolved_reply(reply: str) -> bool:
    """True when ``reply`` is the engine's "couldn't understand" fallback.

    Covers both the "Did you mean…" disambiguation lists and the scoped out-of-scope
    message. Used to decide whether the LLM may answer the message as general chat.
    """
    r = (reply or "").strip()
    if not r:
        return False
    if r.startswith("I'm not sure I understood that"):
        return True
    if r.startswith("I'm your bank's virtual assistant"):
        return True
    # The router's abstain reply. Must be recognised here, or an off-topic question would
    # never reach the general-chat path and the customer would get the capability list
    # instead of an answer to "what's the capital of France".
    if r.startswith(ABSTAIN_OPENING):
        return True
    oos = (_CARE_OUT_OF_SCOPE.get("response") or "").strip() if isinstance(_CARE_OUT_OF_SCOPE, dict) else ""
    if oos and r == oos:
        return True
    return False


def _should_humanize(response: str, intent: str) -> bool:
    """Only rephrase replies where natural language helps and cannot corrupt content.

    The LLM is the *last* layer, not a mandatory one: when the engine matched an intent or
    answered from a DB lookup, the curated wording is already correct, so it is returned
    verbatim and the customer waits milliseconds instead of seconds. Rephrasing is
    therefore off unless a tenant explicitly turns on ``care_humanize_replies``, and even
    then only for the vague GENERAL_SUPPORT fallback — never for a matched intent or a
    lookup answer. Messages the engine could *not* resolve are handled separately, by the
    general-chat path in handle_chat, which is where the LLM earns its latency.

    Also skipped for anything containing a link/token, or a multi-line / bulleted list,
    where a rephrase could break a URL or drop rows.
    """
    if not response:
        return False
    if not settings.care_humanize_replies:
        return False
    if intent and intent != "GENERAL_SUPPORT":
        return False
    if "http" in response or "\n" in response.strip():
        return False
    if any(marker in response for marker in ("•", "- ", "|")):
        return False
    return True


async def handle_chat(
    db: AsyncSession,
    bank: TenantBank,
    session_id: str,
    customer_id: str,
    message: str,
    channel: str,
    model_artifact_uri: str | None = None,
) -> Dict[str, Any]:
    """Public entry: run the deterministic engine, then optionally humanise the reply.

    The deterministic result is always the source of truth and the fallback. When the
    care LLM is enabled, its rephrase is used only if it passes the grounding checks in
    care_grounding (no invented numbers, sane length); otherwise the template reply is
    returned unchanged. This keeps the banking answer correct whether or not the LLM is
    available or trustworthy on a given turn.
    """
    # Every analytics event written while handling this turn is attributed to this bank.
    _CURRENT_TENANT_ID.set(str(bank.id))
    result = await _handle_chat_deterministic(
        db=db, bank=bank, session_id=session_id, customer_id=customer_id,
        message=message, channel=channel, model_artifact_uri=model_artifact_uri,
    )
    # The deterministic pass already read the conversation; take it from there rather than
    # querying again. It is popped immediately so it cannot reach the API response.
    prior_turns: List[Dict[str, str]] = result.pop("_history", None) or []
    # Same contract: popped here so the account facts used for grounding can never be echoed
    # back to the client as part of the response.
    followup_facts: str | None = result.pop("_followup_facts", None)
    # The current message is written and flushed before that history is read, so it is
    # already the last entry. Sending it as history *and* as the message being answered
    # would show the model the same sentence twice and invite it to answer the echo.
    if prior_turns and (prior_turns[-1].get("content") or "").strip() == (message or "").strip():
        prior_turns = prior_turns[:-1]
    # What the assistant said last, so a follow-up's "it" / "that one" has a referent.
    # What the assistant said on the turn BEFORE this one, so a follow-up's "it" / "that one"
    # has a referent. The deterministic draft for the *current* turn is already in the
    # transcript by now, and handing that over as "what you just said" made the model continue
    # it: asked about the weather, it was shown the abstain reply it had not yet sent and
    # produced a paraphrase of "Did you mean one of these?" as its own answer.
    _draft = (result.get("response") or "").strip()
    last_assistant = next(
        (
            (t.get("content") or "")
            for t in reversed(prior_turns)
            if (t.get("role") or "") == "assistant"
            and (t.get("content") or "").strip() != _draft
        ),
        "",
    )

    # Surface which layer produced the reply the customer sees, so clients (and the
    # demo UI) can distinguish a deterministic template from an LLM-rephrased answer.
    # Default: the deterministic engine authored and sent the reply verbatim.
    result["humanized"] = False
    result["model_used"] = "deterministic"
    try:
        # "Why?" / "what do you mean?" about the reply we just sent. Handled before the
        # general-chat path because a bare "why" carries no topic of its own: routed as a
        # fresh message it produced a "Did you mean: share my otp / what is phishing" list,
        # which answers a question the customer never asked. Grounded strictly on the previous
        # assistant turn, so the model explains what was said and cannot add account facts.
        # Every LLM call below runs on a worker thread. All three are synchronous and slow
        # for seconds at a time — llama.cpp decodes on the GPU, a hosted endpoint waits on a
        # socket — and awaiting them inline would hold the event loop for the whole
        # generation, queueing every other request on the process (fraud scoring included)
        # behind one customer's chat message. The streaming path already did this via
        # _aiter_blocking; this is the same guarantee for the non-streaming path.
        explained = await asyncio.to_thread(_maybe_explain_previous_turn, message, prior_turns)
        if explained:
            result["response"] = explained
            result["intent"] = "CLARIFICATION"
            result["suggested_actions"] = []
            result["humanized"] = True
            result["model_used"] = settings.care_llm_model
            return result

        # A follow-up about this customer's own account that no handler could parse. Before
        # falling through to general chat — whose prompt correctly insists it has NO account
        # access, and which therefore answers "which case is under review?" with "I'm not sure
        # which case you're referring to" — try answering it from the facts read this turn.
        #
        # The model is given the rows and nothing else, and every figure it states must already
        # appear in them (_validate_followup), so this widens what can be *asked* without
        # widening what can be *claimed*. A rejected or empty answer keeps the deterministic
        # reply, which is why this is safe to try before the safer-sounding fallback.
        if (
            settings.care_llm_enabled
            and result.get("unresolved")
            and followup_facts
            # Pleasantries and off-topic remarks stay with general chat, which is written for
            # them. Answering "how are you?" out of a fraud-case facts block produces "I don't
            # have that information" — technically true and a worse reply than the one the
            # other path already gives.
            and not _is_smalltalk_or_offtopic(message)
        ):
            from app.services.care_grounding import maybe_grounded_followup

            grounded = await asyncio.to_thread(
                maybe_grounded_followup,
                message,
                followup_facts,
                last_assistant,
            )
            if grounded:
                result["response"] = grounded
                result["intent"] = "FOLLOW_UP"
                result["humanized"] = True
                result["model_used"] = settings.care_llm_model
                _log_care_event(
                    {"kind": "care_reply", "source": "grounded_followup",
                     "intent": "FOLLOW_UP", "user_message": message}
                )
                return result

        # General / non-banking message the deterministic engine could not map to a
        # banking intent: let the LLM answer it conversationally (greetings, small talk,
        # general questions). The general-chat prompt forbids inventing account facts,
        # giving advice, or asking for credentials, so this stays safe. If the LLM is off
        # or its reply fails the safety check, we keep the deterministic "Did you mean…".
        if (
            settings.care_llm_enabled
            and result.get("unresolved")
            and not _is_reference_like(message)
        ):
            from app.services.care_grounding import maybe_general_chat

            _now, _tz = _tenant_now(bank)
            general = await asyncio.to_thread(
                maybe_general_chat,
                message,
                today=f"{_now.strftime('%A, %d %B %Y')} ({_tz})",
                history=prior_turns,
                bank_name=(bank.tone_config or {}).get("bank_name"),
            )
            if general:
                result["response"] = general
                result["intent"] = "GENERAL_CHAT"
                result["suggested_actions"] = []
                result["humanized"] = True
                result["model_used"] = settings.care_llm_model
                return result

        if settings.care_llm_enabled and _should_humanize(
            result.get("response", ""), str(result.get("intent", ""))
        ):
            from app.services.care_grounding import maybe_humanize_reply

            humanized = await asyncio.to_thread(
                maybe_humanize_reply,
                user_message=message,
                draft_reply=result["response"],
                facts={"intent": result.get("intent")},
            )
            if humanized:
                result["response"] = humanized
                result["humanized"] = True
                result["model_used"] = settings.care_llm_model
    except Exception:  # noqa: BLE001 - never let rephrasing break the reply
        pass
    return result


# Server-side pacing for the typed-out reply. The client used to fake this locally, which
# meant the customer stared at a spinner for the whole backend latency and then watched a
# cosmetic animation of text that had already arrived. Pacing here makes the effect honest:
# what appears on screen is what the server has actually produced so far.
_TYPING_TARGET_MS = 1400          # aim to finish revealing a reply in about this long
_TYPING_TICK_MS = 30              # wall-clock gap between chunks
_TYPING_MIN_CHARS = 3             # never crawl one character at a time on a long reply


def _typing_chunks(text: str) -> List[str]:
    """Split a finished reply into word-boundary chunks sized to reveal in ~_TYPING_TARGET_MS.

    Chunked on whitespace rather than by character count so words never appear half-written,
    and scaled by length so a 600-character statement listing does not take thirty seconds
    to draw while a six-word acknowledgement still visibly types.
    """
    if not text:
        return []
    ticks = max(1, _TYPING_TARGET_MS // _TYPING_TICK_MS)
    target = max(_TYPING_MIN_CHARS, math.ceil(len(text) / ticks))
    chunks: List[str] = []
    current = ""
    # keepends-style split that preserves the whitespace, so reassembling the chunks
    # reproduces the reply exactly — including the newlines in a transaction list.
    for token in re.split(r"(\s+)", text):
        if not token:
            continue
        current += token
        if len(current) >= target and not token.isspace():
            chunks.append(current)
            current = ""
    if current:
        chunks.append(current)
    return chunks


def _last_exchange(prior_turns: List[Dict[str, str]]) -> tuple[str | None, str | None]:
    """The most recent assistant reply, and the customer message it answered."""
    last_assistant = None
    last_user = None
    for turn in reversed(prior_turns or []):
        role = (turn.get("role") or "").lower()
        content = (turn.get("content") or "").strip()
        if not content:
            continue
        if last_assistant is None and role == "assistant":
            last_assistant = content
            continue
        if last_assistant is not None and role == "user":
            last_user = content
            break
    return last_assistant, last_user


def _should_explain_previous(message: str, prior_turns: List[Dict[str, str]]) -> tuple[str, str | None] | None:
    """(grounding, last_user) when this turn is a follow-up about the previous reply."""
    if not settings.care_llm_enabled:
        return None
    from app.services.care_grounding import is_continuation_question

    if not is_continuation_question(message):
        return None
    last_assistant, last_user = _last_exchange(prior_turns)
    if not last_assistant:
        return None
    # Never explain our own "I didn't understand you" — there is nothing to explain, and the
    # customer would get a paragraph about why the assistant is confused.
    if _is_unresolved_reply(last_assistant):
        return None
    return last_assistant, last_user


def _maybe_explain_previous_turn(message: str, prior_turns: List[Dict[str, str]]) -> str | None:
    ctx = _should_explain_previous(message, prior_turns)
    if ctx is None:
        return None
    from app.services.care_grounding import maybe_explain_previous

    return maybe_explain_previous(message, ctx[0], ctx[1])


async def _aiter_blocking(make_iterator):
    """Consume a blocking generator without stalling the event loop.

    ``stream_general_chat`` wraps llama.cpp, whose decode is synchronous and CPU/GPU-bound
    for seconds at a time. Iterating it directly from an async generator would hold the
    loop for the whole generation, so every other request on the process — fraud scoring
    included — would queue behind one customer's chat message. The generator therefore runs
    on a worker thread and its items cross back over an asyncio queue.

    Exceptions are forwarded rather than swallowed, so the caller's safety handling
    (``CareGenerationRejected``) still works exactly as it would inline.
    """
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue(maxsize=64)
    done = object()

    def _worker() -> None:
        try:
            for item in make_iterator():
                asyncio.run_coroutine_threadsafe(queue.put(item), loop).result()
        except BaseException as exc:  # noqa: BLE001 - forwarded to the consumer below
            asyncio.run_coroutine_threadsafe(queue.put(exc), loop).result()
            return
        asyncio.run_coroutine_threadsafe(queue.put(done), loop).result()

    worker = loop.run_in_executor(None, _worker)
    try:
        while True:
            item = await queue.get()
            if item is done:
                break
            if isinstance(item, BaseException):
                raise item
            yield item
    finally:
        await worker


async def handle_chat_stream(
    db: AsyncSession,
    bank: TenantBank,
    session_id: str,
    customer_id: str,
    message: str,
    channel: str,
    model_artifact_uri: str | None = None,
):
    """Same turn as ``handle_chat``, delivered incrementally.

    Yields ``(event, payload)`` pairs for the caller to serialise onto the wire:

      ``status`` — work is in progress; gives the client something truthful to show while a
                   7–14s LLM turn is decoding, instead of an indefinite spinner.
      ``delta``  — more reply text. Concatenating every delta reproduces the final reply.
      ``reset``  — discard every delta sent for this message and start again. Emitted when a
                   partially streamed LLM reply fails a safety check: the deterministic reply
                   is then streamed in its place, so the customer never keeps a half-written
                   answer the bank has rejected.
      ``done``   — the turn is complete; carries the same metadata as the non-streaming
                   response (intent, suggested actions, pdf url, which layer answered).

    The deterministic engine still authors every banking fact, exactly as in ``handle_chat``.
    Streaming changes the delivery, not the source of truth.
    """
    _CURRENT_TENANT_ID.set(str(bank.id))
    yield "status", {"text": "Looking at your account…"}

    result = await _handle_chat_deterministic(
        db=db, bank=bank, session_id=session_id, customer_id=customer_id,
        message=message, channel=channel, model_artifact_uri=model_artifact_uri,
    )
    prior_turns: List[Dict[str, str]] = result.pop("_history", None) or []
    if prior_turns and (prior_turns[-1].get("content") or "").strip() == (message or "").strip():
        prior_turns = prior_turns[:-1]
    # Popped so the grounding facts cannot be streamed to the client as part of the payload.
    followup_facts: str | None = result.pop("_followup_facts", None)
    # What the assistant said on the turn BEFORE this one, so a follow-up's "it" / "that one"
    # has a referent. The deterministic draft for the *current* turn is already in the
    # transcript by now, and handing that over as "what you just said" made the model continue
    # it: asked about the weather, it was shown the abstain reply it had not yet sent and
    # produced a paraphrase of "Did you mean one of these?" as its own answer.
    _draft = (result.get("response") or "").strip()
    last_assistant = next(
        (
            (t.get("content") or "")
            for t in reversed(prior_turns)
            if (t.get("role") or "") == "assistant"
            and (t.get("content") or "").strip() != _draft
        ),
        "",
    )

    result["humanized"] = False
    result["model_used"] = "deterministic"

    # ---- "Why?" about the reply we just sent -----------------------------------------
    explain_ctx = _should_explain_previous(message, prior_turns)
    if explain_ctx is not None:
        from app.services.care_grounding import CareGenerationRejected, stream_explain_previous

        grounding, last_user = explain_ctx
        streamed = ""
        try:
            yield "status", {"text": "Let me explain…"}
            async for piece in _aiter_blocking(
                lambda: stream_explain_previous(message, grounding, last_user)
            ):
                streamed += piece
                yield "delta", {"text": piece}
        except CareGenerationRejected:
            # The numeric check runs on the finished text, so a rejection can arrive after
            # some of it is on screen. Retract it rather than leave a figure we can't stand
            # behind, and fall through to the deterministic reply below.
            if streamed:
                yield "reset", {}
            streamed = ""
        except Exception:  # noqa: BLE001
            if streamed:
                yield "reset", {}
            streamed = ""

        if streamed.strip():
            result["response"] = streamed.strip()
            result["intent"] = "CLARIFICATION"
            result["suggested_actions"] = []
            result["humanized"] = True
            result["model_used"] = settings.care_llm_model
            await _replace_last_assistant_message(
                db, session_id, bank, result["response"], "CLARIFICATION"
            )
            yield "done", result
            return

    # ---- Grounded follow-up: stream an answer read off this customer's own rows -------
    # Ahead of general chat for the reason given in handle_chat: general chat is required to
    # deny having any account access, so it cannot answer a question about the list the
    # customer is looking at. Every figure the model states must already be in the facts, and a
    # rejection retracts what was streamed and falls through to the deterministic reply.
    if (
        settings.care_llm_enabled
        and result.get("unresolved")
        and followup_facts
        and not _is_smalltalk_or_offtopic(message)
    ):
        from app.services.care_grounding import CareGenerationRejected, stream_grounded_followup

        streamed = ""
        try:
            yield "status", {"text": "Checking your account…"}
            _last_assistant = last_assistant
            async for piece in _aiter_blocking(
                lambda: stream_grounded_followup(message, followup_facts, _last_assistant)
            ):
                streamed += piece
                yield "delta", {"text": piece}
        except CareGenerationRejected:
            if streamed:
                yield "reset", {}
            streamed = ""
        except Exception:  # noqa: BLE001 - never let the LLM break the turn
            if streamed:
                yield "reset", {}
            streamed = ""

        if streamed.strip():
            result["response"] = streamed.strip()
            result["intent"] = "FOLLOW_UP"
            result["humanized"] = True
            result["model_used"] = settings.care_llm_model
            await _replace_last_assistant_message(
                db, session_id, bank, result["response"], "FOLLOW_UP"
            )
            _log_care_event(
                {"kind": "care_reply", "source": "grounded_followup_stream",
                 "intent": "FOLLOW_UP", "user_message": message}
            )
            yield "done", result
            return

    # ---- General chat: stream the model's own tokens ---------------------------------
    # This is the one path where the text genuinely does not exist yet, so streaming buys
    # real latency rather than just an animation.
    if (
        settings.care_llm_enabled
        and result.get("unresolved")
        and not _is_reference_like(message)
    ):
        from app.services.care_grounding import CareGenerationRejected, stream_general_chat

        _now, _tz = _tenant_now(bank)
        streamed = ""
        try:
            yield "status", {"text": "Thinking…"}
            today = f"{_now.strftime('%A, %d %B %Y')} ({_tz})"
            _bank_name = (bank.tone_config or {}).get("bank_name")
            async for piece in _aiter_blocking(
                lambda: stream_general_chat(
                    message, today=today, history=prior_turns, bank_name=_bank_name
                )
            ):
                streamed += piece
                yield "delta", {"text": piece}
        except CareGenerationRejected:
            # Safety check tripped mid-reply. Retract everything shown so far and fall
            # through to the deterministic answer below.
            if streamed:
                yield "reset", {}
            streamed = ""
        except Exception:  # noqa: BLE001 - never let the LLM break the turn
            if streamed:
                yield "reset", {}
            streamed = ""

        if streamed.strip():
            result["response"] = streamed.strip()
            result["intent"] = "GENERAL_CHAT"
            result["suggested_actions"] = []
            result["humanized"] = True
            result["model_used"] = settings.care_llm_model
            # Persist what the customer was actually shown, not the deterministic draft the
            # engine wrote before the model answered — otherwise the stored transcript and
            # the conversation the customer remembers disagree.
            await _replace_last_assistant_message(db, session_id, bank, result["response"], "GENERAL_CHAT")
            yield "done", result
            return

    # ---- Statement: build it now, and say what is happening while it builds -----------
    # A turn that produced a download link is a turn that promised a document. Building it here,
    # before the reply is paced out, means the progress lines describe work in flight and the link
    # is live the moment the customer reads about it — instead of the old "Done" arriving
    # instantly and the real wait ambushing them after the tap.
    if result.get("pdf_url"):
        async for stage in _statement_build_stages(db, bank, str(result["pdf_url"])):
            yield "status", {"text": stage}

    # ---- Deterministic reply: pace it out so it reads as writing ---------------------
    text = result.get("response") or ""
    for chunk in _typing_chunks(text):
        yield "delta", {"text": chunk}
        await asyncio.sleep(_TYPING_TICK_MS / 1000)
    yield "done", result


async def _replace_last_assistant_message(
    db: AsyncSession,
    session_id: str,
    bank: TenantBank,
    content: str,
    intent: str,
) -> None:
    """Overwrite the assistant turn just written by the deterministic engine.

    The engine records its own draft before the LLM has spoken. When the LLM's reply is the
    one delivered, the stored transcript has to say so — support agents, audits and the care
    training pipeline all read these rows, and a transcript that differs from what the
    customer saw is worse than no transcript.
    """
    try:
        session_row = (
            await db.execute(
                select(ChatSession).where(
                    ChatSession.tenant_id == bank.id,
                    ChatSession.metadata_["external_session_id"].as_string() == session_id,
                )
            )
        ).scalar_one_or_none()
        if session_row is None:
            return
        last = (
            await db.execute(
                select(ChatMessage)
                .where(ChatMessage.session_id == session_row.id, ChatMessage.role == "assistant")
                .order_by(ChatMessage.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if last is not None:
            last.content = content
            last.intent = intent
            await db.flush()
    except SQLAlchemyError:  # noqa: BLE001 - transcript bookkeeping must not fail the turn
        logger.warning("care_transcript_update_failed", exc_info=True)


async def _handle_chat_deterministic(
    db: AsyncSession,
    bank: TenantBank,
    session_id: str,
    customer_id: str,
    message: str,
    channel: str,
    model_artifact_uri: str | None = None,
) -> Dict[str, Any]:
    t0 = time.perf_counter()

    session = await _get_or_create_session(db, bank, session_id, channel)

    customer = await _resolve_customer(db, bank, customer_id)
    customer_ctx = await _summarise_customer_context(db, bank, customer)
    # Full snapshot of who we're talking to: cards, tenure, spend habits, fraud posture.
    # Read once per turn and shared by every handler below, so the assistant answers from
    # one consistent view of the customer rather than a lookup per question.
    profile = await build_customer_profile(db, bank, customer)
    customer_ctx["profile"] = profile
    if customer:
        session.customer_id = customer.id
        await db.flush()

    user_msg = ChatMessage(
        session_id=session.id,
        role="user",
        content=message,
        intent=None,
        confidence=None,
    )
    db.add(user_msg)
    await db.flush()

    # ---- A person owns this conversation: say so and get out of the way -------------------
    # Placed immediately after the customer's message is stored, and before any handler runs, so
    # the message reaches the agent either way. Without this the assistant kept answering after a
    # handoff — the customer is told a human is coming, types "are you there?", and a bot replies,
    # which is worse than never offering the handoff at all.
    handoff = handoff_state(session)
    if handoff:
        escalation = (
            await db.execute(
                select(CareEscalation).where(
                    CareEscalation.tenant_id == bank.id,
                    CareEscalation.id == uuid.UUID(str(handoff["escalation_id"])),
                )
            )
        ).scalars().first()

        # The customer's own way out, and the only one that does not depend on an agent showing up.
        if wants_to_leave_handoff(message) or escalation is None or escalation.status in (
            "RESOLVED",
            "CANCELLED",
        ):
            end_handoff(session)
            if escalation is not None and escalation.status not in ("RESOLVED", "CANCELLED"):
                escalation.status = "CANCELLED"
                escalation.resolution_note = "Customer returned to the assistant."
                escalation.resolved_at = datetime.now(timezone.utc)
            await db.flush()
            if wants_to_leave_handoff(message):
                reply = "No problem — I've cancelled that and I'm back with you. What do you need?"
                db.add(
                    ChatMessage(
                        session_id=session.id, role="assistant", content=reply,
                        intent="HUMAN_ESCALATION", confidence=None,
                    )
                )
                return {
                    "session_id": str(session_id),
                    "intent": "HUMAN_ESCALATION",
                    "response": reply,
                    "escalate_to_human": False,
                    "suggested_actions": ["What can you do", "What's my balance?"],
                    "processing_time_ms": int((time.perf_counter() - t0) * 1000),
                }
            # The case closed while they were typing: fall through and let the assistant answer.
        else:
            since = handoff.get("since")
            waited = 0
            try:
                started = datetime.fromisoformat(str(since))
                if started.tzinfo is None:
                    started = started.replace(tzinfo=timezone.utc)
                waited = int((datetime.now(timezone.utc) - started).total_seconds() // 60)
            except (TypeError, ValueError):
                pass
            reply = handoff_receipt(escalation, bank, waited)
            db.add(
                ChatMessage(
                    session_id=session.id, role="assistant", content=reply,
                    intent="HUMAN_HANDOFF", confidence=None,
                )
            )
            _log_care_event(
                {"kind": "care_reply", "source": "handoff_receipt", "intent": "HUMAN_HANDOFF",
                 "reference_code": (escalation.reference_code if escalation else None),
                 "waited_minutes": waited}
            )
            return {
                "session_id": str(session_id),
                "intent": "HUMAN_HANDOFF",
                "response": reply,
                "escalate_to_human": True,
                "suggested_actions": ["Never mind, carry on"],
                "processing_time_ms": int((time.perf_counter() - t0) * 1000),
            }

    if customer:
        history = await _get_recent_messages_by_customer(db, bank, customer, limit=20)
    else:
        history = await _get_recent_messages(db, session.id, limit=20)

    # Opening turn of this conversation: no assistant has spoken in this session yet. The
    # customer's own message is already in `history`, so the test is on assistant turns only.
    is_first_turn = not any(
        (m.get("role") or "").lower() == "assistant"
        for m in await _get_recent_messages(db, session.id, limit=6)
    )

    # Handler precedence for a signed-in customer. The order is the safety property, not a
    # style choice:
    #   1. card actions — a live consent question must consume the customer's "yes" before
    #      any other yes/no handler (or the LLM) can read it as agreement to something else;
    #   2. the transaction date-range flow — owns "which period?" and "which row?" replies;
    #   3. single-transaction detail lookup by id;
    #   4. profile questions, then fraud-history questions, then general analytics.
    if customer:
        # Immediately after card actions, and before anything that reads the word "account".
        # We cannot block an account, so this says so and offers the two things that are real:
        # the card block, which happens straight away, and a person. Both matter — a customer who
        # says this is usually frightened, and the useless-but-honest answer is still useless.
        if _wants_account_block(message):
            contact = (bank.tone_config or {}).get("support_phone_24h") or (
                bank.tone_config or {}
            ).get("support_phone")
            call_line = f" or call us on {contact}" if contact else ""
            ab_reply = (
                "I can't put a block on the whole account from here — that has to be done by our "
                "team.\n\n"
                "What I **can** do right now is block your card, which takes effect immediately "
                "and stops anything further being spent on it. Say **block my card** and I'll "
                "confirm which one.\n\n"
                f"If money is moving right now, ask for an agent{call_line} — I'll mark it urgent."
            )
            db.add(
                ChatMessage(
                    session_id=session.id,
                    role="assistant",
                    content=ab_reply,
                    intent="ACCOUNT_BLOCK",
                    confidence=None,
                )
            )
            _log_care_event(
                {"kind": "care_reply", "source": "account_block_unsupported",
                 "intent": "ACCOUNT_BLOCK", "user_message": message, "has_customer": True}
            )
            return {
                "session_id": str(session_id),
                "intent": "ACCOUNT_BLOCK",
                "response": ab_reply,
                "escalate_to_human": False,
                "suggested_actions": ["Block my card", "Talk to agent"],
                "processing_time_ms": int((time.perf_counter() - t0) * 1000),
            }

        card_action = await maybe_card_action_reply(db, bank, customer, session, message)
        if card_action is not None:
            ca_reply, ca_intent, ca_escalate = card_action
            db.add(
                ChatMessage(
                    session_id=session.id,
                    role="assistant",
                    content=ca_reply,
                    intent=ca_intent,
                    confidence=None,
                )
            )
            _log_care_event(
                {
                    "kind": "care_reply",
                    "source": "card_action",
                    "intent": ca_intent,
                    "user_message": message,
                    "has_customer": True,
                    "escalate": ca_escalate,
                }
            )
            return {
                "session_id": str(session_id),
                "intent": ca_intent,
                # An action the bank refused, timed out on, or cannot perform hands the
                # customer to a person: the assistant has done what it can and the card is
                # not in the state the customer asked for.
                "escalate_to_human": ca_escalate,
                "response": ca_reply,
                "suggested_actions": (
                    ["Talk to agent", "My cards"]
                    if ca_escalate
                    else ["My cards", "Show flagged transactions", "Talk to agent"]
                ),
                "processing_time_ms": int((time.perf_counter() - t0) * 1000),
            }

        # "Do you have access to my account?", "what can you do?" — a question about the
        # assistant itself. Answered before the rules engine because keyword matching sends
        # these to whichever banking script shares a word with them ("access" + "account"
        # matched ACCOUNT_LOCKED and returned instructions for unlocking a locked account).
        if _wants_capability_answer(message):
            cap_reply = await _capability_reply(db, bank, customer, profile)
            db.add(
                ChatMessage(
                    session_id=session.id,
                    role="assistant",
                    content=cap_reply,
                    intent="CAPABILITY_INFO",
                    confidence=None,
                )
            )
            return {
                "session_id": str(session_id),
                "intent": "CAPABILITY_INFO",
                "response": cap_reply,
                "escalate_to_human": False,
                "suggested_actions": ["What's my balance?", "Show my transactions", "Block my card"],
                "processing_time_ms": int((time.perf_counter() - t0) * 1000),
            }

        # "What's my balance?" — read live from the bank's core. Placed before the rules engine
        # so it cannot be answered by the curated "you can see it in the app" script, which is
        # the one answer a customer already inside the app does not need.
        # Before the balance branch: both questions mention "account", and the set of accounts
        # is a different question from the money in one of them.
        if _wants_account_overview(message):
            acc_reply = await _account_overview_reply(db, bank, customer)
            db.add(
                ChatMessage(
                    session_id=session.id,
                    role="assistant",
                    content=acc_reply,
                    intent="ACCOUNT_OVERVIEW",
                    confidence=None,
                )
            )
            return {
                "session_id": str(session_id),
                "intent": "ACCOUNT_OVERVIEW",
                "response": acc_reply,
                "escalate_to_human": False,
                "suggested_actions": ["What is my balance", "Show my transactions", "Talk to agent"],
                "processing_time_ms": int((time.perf_counter() - t0) * 1000),
            }

        bank_info_kind = _bank_info_question_kind(message)
        if bank_info_kind is not None:
            bi_reply = await _bank_info_reply(db, bank, message, kind=bank_info_kind)
            db.add(
                ChatMessage(
                    session_id=session.id,
                    role="assistant",
                    content=bi_reply,
                    intent="BANK_INFO",
                    confidence=None,
                )
            )
            return {
                "session_id": str(session_id),
                "intent": "BANK_INFO",
                "response": bi_reply,
                "escalate_to_human": False,
                # A product answer offers to go deeper on the product; the generic list is only
                # right when this handler had nothing specific to say.
                "suggested_actions": _take_turn_actions(
                    ["What can you do", "Show my transactions", "Talk to agent"]
                ),
                "processing_time_ms": int((time.perf_counter() - t0) * 1000),
            }

        if _wants_balance(message):
            bal_reply = await _balance_reply(db, bank, customer, profile)
            db.add(
                ChatMessage(
                    session_id=session.id,
                    role="assistant",
                    content=bal_reply,
                    intent="BALANCE_INQUIRY",
                    confidence=None,
                )
            )
            return {
                "session_id": str(session_id),
                "intent": "BALANCE_INQUIRY",
                "response": bal_reply,
                "escalate_to_human": False,
                "suggested_actions": ["Show my transactions", "Show flagged transactions", "Talk to agent"],
                "processing_time_ms": int((time.perf_counter() - t0) * 1000),
            }

        # "Which case is still under review?" — before the transaction flows, which would treat
        # it as neither a row number nor a period, drop the pending list and let it fall through
        # to the LLM. That is exactly how a question about the assistant's own previous sentence
        # ended up answered with "I'm not sure which case you're referring to".
        if _wants_open_case_detail(message):
            oc_reply, oc_pdf = await _open_cases_reply(db, bank, customer, session)
            db.add(
                ChatMessage(
                    session_id=session.id,
                    role="assistant",
                    content=oc_reply,
                    intent="FRAUD_CASE_STATUS",
                    confidence=None,
                )
            )
            return {
                "session_id": str(session_id),
                "intent": "FRAUD_CASE_STATUS",
                "response": oc_reply,
                "escalate_to_human": False,
                "suggested_actions": _take_turn_actions(
                    ["Show flagged transactions", "Block my card", "Talk to agent"]
                ),
                "processing_time_ms": int((time.perf_counter() - t0) * 1000),
                "pdf_url": oc_pdf,
            }

        # Read the pending purpose before the call clears it: a statement produced by
        # answering "which period?" must be filed as STATEMENT_REQUEST, not TRANSACTION_LOOKUP.
        # Otherwise the same outcome carries two different intents depending on whether the
        # customer named the period up front, and the traces and KPIs disagree with each other.
        _pending_purpose = ((session.metadata_ or {}).get("tx_range_pending") or {}).get("purpose")
        range_flow = await _maybe_tx_range_flow_reply(db, bank, customer, session, message)
        if range_flow is not None:
            rf_reply, rf_pdf = range_flow
            rf_intent = "STATEMENT_REQUEST" if _pending_purpose == "statement" else "TRANSACTION_LOOKUP"
            db.add(
                ChatMessage(
                    session_id=session.id,
                    role="assistant",
                    content=rf_reply,
                    intent=rf_intent,
                    confidence=None,
                )
            )
            return {
                "session_id": str(session_id),
                "intent": rf_intent,
                "response": rf_reply,
                "escalate_to_human": False,
                # The pick and detail handlers inside this flow offer their own chips — the row
                # numbers when they ask which one, and the next real action once they answer.
                "suggested_actions": _take_turn_actions(
                    ["Download PDF statement", "Talk to agent"]
                ),
                "processing_time_ms": int((time.perf_counter() - t0) * 1000),
                "pdf_url": rf_pdf,
            }

        # Statement requests. After the range flow, so that a pending "which period?" answer
        # reaches _run_tx_range_search first, and before the detail lookup, which would
        # otherwise treat "print my statement" as a payment to investigate.
        statement = await _maybe_statement_reply(db, bank, customer, session, message)
        if statement is not None:
            st_reply, st_pdf = statement
            db.add(
                ChatMessage(
                    session_id=session.id,
                    role="assistant",
                    content=st_reply,
                    intent="STATEMENT_REQUEST",
                    confidence=None,
                )
            )
            return {
                "session_id": str(session_id),
                "intent": "STATEMENT_REQUEST",
                "response": st_reply,
                "escalate_to_human": False,
                "suggested_actions": (
                    ["Download PDF statement", "Show my transactions"]
                    if st_pdf
                    else ["Show my transactions", "Talk to agent"]
                ),
                "processing_time_ms": int((time.perf_counter() - t0) * 1000),
                "pdf_url": st_pdf,
            }

        detail_lookup = await _maybe_transaction_detail_lookup_reply(
            db, bank, customer, session, message
        )
        if detail_lookup is not None:
            dl_reply, dl_pdf = detail_lookup
            assistant_msg = ChatMessage(
                session_id=session.id,
                role="assistant",
                content=dl_reply,
                intent="TRANSACTION_DETAIL_LOOKUP",
                confidence=None,
            )
            db.add(assistant_msg)
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            return {
                "session_id": str(session_id),
                "intent": "TRANSACTION_DETAIL_LOOKUP",
                "response": dl_reply,
                "escalate_to_human": False,
                # This handler asks "roughly when was it?" on some turns — those offer the
                # periods as chips instead of leaving the customer to phrase one.
                "suggested_actions": _take_turn_actions(
                    ["View transactions", "Block my card", "Talk to agent"]
                ),
                "processing_time_ms": elapsed_ms,
                "pdf_url": dl_pdf,
            }

        # "What email do you have for me?" — registered contact details, partially masked.
        # Ahead of the name handler because "my details" overlaps both, and the specific
        # question deserves the specific answer.
        _contact_fields = _wants_contact_details(message)
        if _contact_fields:
            ct_reply = await _contact_details_reply(db, bank, customer, session, _contact_fields)
            db.add(
                ChatMessage(session_id=session.id, role="assistant", content=ct_reply,
                            intent="CONTACT_DETAILS", confidence=None)
            )
            return {
                "session_id": str(session_id),
                "intent": "CONTACT_DETAILS",
                "response": ct_reply,
                "escalate_to_human": False,
                "suggested_actions": ["What's my balance?", "My cards", "Talk to agent"],
                "processing_time_ms": int((time.perf_counter() - t0) * 1000),
            }

        # "Which name is on the account?" — read from the bank's customer records. Before the
        # profile handler, which would otherwise answer with the whole profile card.
        if _wants_account_name(message):
            nm_reply = await _account_name_reply(db, bank, customer, session)
            db.add(
                ChatMessage(session_id=session.id, role="assistant", content=nm_reply,
                            intent="ACCOUNT_NAME", confidence=None)
            )
            return {
                "session_id": str(session_id),
                "intent": "ACCOUNT_NAME",
                "response": nm_reply,
                "escalate_to_human": False,
                "suggested_actions": ["What's my balance?", "Show my transactions", "Talk to agent"],
                "processing_time_ms": int((time.perf_counter() - t0) * 1000),
            }

        # "How much did I spend on fuel this week?" — a total, from the ledger. Before the
        # transaction handlers, which would otherwise answer a money question with a list.
        if _wants_spend_total(message):
            sp_reply, sp_pdf = await _spend_reply(db, bank, customer, message)
            db.add(
                ChatMessage(session_id=session.id, role="assistant", content=sp_reply,
                            intent="SPEND_SUMMARY", confidence=None)
            )
            return {
                "session_id": str(session_id),
                "intent": "SPEND_SUMMARY",
                "response": sp_reply,
                "escalate_to_human": False,
                "suggested_actions": ["Show my transactions", "Download PDF statement", "Talk to agent"],
                "processing_time_ms": int((time.perf_counter() - t0) * 1000),
                "pdf_url": sp_pdf,
            }

        # "Show all MTN transactions", "find my electricity payments" — a filtered listing.
        merchant_search = await _maybe_merchant_search_reply(db, bank, customer, session, message)
        if merchant_search is not None:
            ms_reply, ms_pdf = merchant_search
            db.add(
                ChatMessage(session_id=session.id, role="assistant", content=ms_reply,
                            intent="TRANSACTION_SEARCH", confidence=None)
            )
            return {
                "session_id": str(session_id),
                "intent": "TRANSACTION_SEARCH",
                "response": ms_reply,
                "escalate_to_human": False,
                "suggested_actions": ["Download PDF statement", "Show my transactions", "Talk to agent"],
                "processing_time_ms": int((time.perf_counter() - t0) * 1000),
                "pdf_url": ms_pdf,
            }

        # "What do you know about me?", "which cards do I hold?", "am I flagged?" — answered
        # from the profile snapshot read at the top of this turn.
        if _wants_profile_summary(message):
            # Identity comes from the bank's records, not from us — fold it in so the profile
            # card leads with who the customer is rather than an opaque account id.
            _acct = await _cached_account_profile(db, bank, customer, session)
            if _acct is not None and _acct.ok:
                profile = {
                    **profile,
                    "account_holder": _acct.customer_name,
                    "contact_email": _acct.masked_email,
                    "contact_phone": _acct.masked_phone,
                    "contact_country": _acct.country,
                }
            profile_reply = format_profile_reply(profile, bank)
            db.add(
                ChatMessage(
                    session_id=session.id,
                    role="assistant",
                    content=profile_reply,
                    intent="PROFILE_SUMMARY",
                    confidence=None,
                )
            )
            _log_care_event(
                {
                    "kind": "care_reply",
                    "source": "profile_summary",
                    "intent": "PROFILE_SUMMARY",
                    "user_message": message,
                    "has_customer": True,
                }
            )
            return {
                "session_id": str(session_id),
                "intent": "PROFILE_SUMMARY",
                "response": profile_reply,
                "escalate_to_human": False,
                "suggested_actions": [
                    "Show my transactions",
                    "Show flagged transactions",
                    "Block my card",
                    "Talk to agent",
                ],
                "processing_time_ms": int((time.perf_counter() - t0) * 1000),
            }

        # "Has anything on my account been flagged as fraud?" — read from the fraud tables,
        # not from a canned reassurance. Placed after the id lookup so a message that names
        # a specific transaction still resolves to that transaction.
        if _wants_fraud_history(message):
            fh_reply, fh_pdf = await _fraud_history_reply(
                db, bank, customer, session, message, profile
            )
            db.add(
                ChatMessage(
                    session_id=session.id,
                    role="assistant",
                    content=fh_reply,
                    intent="FRAUD_HISTORY",
                    confidence=None,
                )
            )
            return {
                "session_id": str(session_id),
                "intent": "FRAUD_HISTORY",
                "response": fh_reply,
                "escalate_to_human": False,
                "suggested_actions": _take_turn_actions(
                    ["Block my card", "Raise dispute", "Talk to agent"]
                ),
                "processing_time_ms": int((time.perf_counter() - t0) * 1000),
                "pdf_url": fh_pdf,
            }

    # Transaction analytics / history Q&A (DB-backed, scoped to this customer)
    analytics = await _maybe_tx_analytics_reply(db, bank, customer, session, message)
    if analytics is not None:
        analytics_reply, pdf_url = analytics
        assistant_msg = ChatMessage(
            session_id=session.id,
            role="assistant",
            content=analytics_reply,
            intent="TRANSACTION_ANALYTICS",
            confidence=None,
        )
        db.add(assistant_msg)
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        return {
            "session_id": str(session_id),
            "intent": "TRANSACTION_ANALYTICS",
            "response": analytics_reply,
            "escalate_to_human": False,
            "suggested_actions": ["View transactions"],
            "processing_time_ms": elapsed_ms,
            "pdf_url": pdf_url,
        }

    # "What is today's date?" — answered from the server clock in the tenant's timezone.
    # Placed after the transaction paths so "what date did my payment clear" stays a lookup.
    if _wants_current_datetime(_normalize_phrase(message)):
        dt_reply = _current_datetime_reply(bank)
        db.add(
            ChatMessage(
                session_id=session.id,
                role="assistant",
                content=dt_reply,
                intent="DATE_TIME",
                confidence=None,
            )
        )
        return {
            "session_id": str(session_id),
            "intent": "DATE_TIME",
            "response": dt_reply,
            "escalate_to_human": False,
            "suggested_actions": INTENT_ACTIONS.get("GENERAL_SUPPORT", []),
            "processing_time_ms": int((time.perf_counter() - t0) * 1000),
        }

    chunks = await _retrieve_knowledge_chunks(db, bank, message, top_k=4)
    support_contact = {}
    closing_message = None
    max_suggestions = 5
    model_threshold = 0.5
    if bank.tone_config:
        tc = bank.tone_config
        if tc.get("support_phone"):
            support_contact["phone"] = str(tc["support_phone"])
        if tc.get("support_email"):
            support_contact["email"] = str(tc["support_email"])
        if tc.get("closing_message"):
            closing_message = str(tc["closing_message"]).strip()
        elif tc.get("bank_name"):
            closing_message = f"Thank you for banking with {tc['bank_name']}, hopefully to see you soon."
        if tc.get("care_max_suggestions") is not None:
            try:
                max_suggestions = max(1, int(tc["care_max_suggestions"]))
            except (TypeError, ValueError):
                pass
        if tc.get("care_model_threshold") is not None:
            try:
                model_threshold = float(tc["care_model_threshold"])
            except (TypeError, ValueError):
                pass
    reply, intent, suggested_actions, escalate = _rule_based_reply(
        message,
        customer_ctx,
        history,
        chunks,
        support_contact=support_contact or None,
        closing_message=closing_message,
        max_suggestions=max_suggestions,
        model_artifact_uri=model_artifact_uri,
    )
    # Captured here, before anything rewrites the opening. _is_unresolved_reply matches on
    # startswith, and the first-turn greeting below prepends "Hi Kay — ", so asking it later
    # returns False for a reply that plainly is the "Did you mean…" fallback. That silently
    # switched off the general-chat path for the first message of every session — the one
    # message most likely to be a greeting or an off-topic opener.
    was_unresolved = _is_unresolved_reply(reply)
    # ---- Human handoff: record it, then say only what actually happened -------------------
    # The rules engine can only raise a flag; it is synchronous and has no database. So the
    # escalation is created here, and the reply it wrote — which used to promise unconditionally
    # that "someone will be with you shortly" — is replaced by one derived from the outcome. See
    # care_escalation.escalation_reply: a bank with an agent inbox gets a reference and a wait, a
    # bank with nowhere to route gets the phone number and no promise, and a failed write says so.
    if escalate:
        # Per-session rate limit: one open handoff per conversation. Asking twice should reassure,
        # not queue a second ticket for the same problem — an agent picking up two rows for one
        # customer wastes the time the escalation existed to save.
        existing_open = await open_escalations_for_session(db, bank, str(session_id))
        if existing_open:
            current = existing_open[0]
            escalate = False
            reply = (
                f"You're already in the queue for a person — your reference is "
                f"**{current.reference_code}**, raised "
                f"{current.created_at.strftime('%d %b at %H:%M') if current.created_at else 'earlier'}"
                f". I haven't raised a second request, so nothing you've told us is lost."
            )
            intent = "HUMAN_ESCALATION"
            suggested_actions = _take_turn_actions(["What can you do", "Show my transactions"])
        else:
            row = await create_escalation(
                db,
                bank,
                session_id=str(session_id),
                chat_session_id=session.id,
                customer=customer,
                customer_external_id=customer_id,
                reason_intent=intent,
                trigger_message=message,
                channel=channel,
                history=history,
                profile=customer_ctx.get("profile"),
            )
            # Hand the conversation over only when there is a queue behind it; start_handoff is a
            # no-op for contact_only, where standing the bot down would leave nobody talking.
            if row is not None:
                start_handoff(session, row, bank)
            reply = escalation_reply(bank, row)
            intent = "HUMAN_ESCALATION"
            # A handoff that could not be recorded is not a handoff, and the flag drives the
            # escalation metric and any downstream alerting — so it must not claim one happened.
            escalate = row is not None
            _log_care_event(
                {
                    "kind": "care_reply",
                    "source": "escalation_created" if row is not None else "escalation_failed",
                    "intent": "HUMAN_ESCALATION",
                    "reference_code": row.reference_code if row is not None else None,
                    "mode": row.mode if row is not None else None,
                    "priority": row.priority if row is not None else None,
                    "user_message": message,
                }
            )
    # Relabel a vague GENERAL_SUPPORT turn with the classifier's intent — but never when the
    # engine deliberately declined to answer.
    #
    # Without that guard this quietly undid the abstention it was sitting behind. "What's my
    # loan balance?" was correctly answered with "did you mean: check my balance, or ask about
    # a loan", and then relabelled BALANCE_INQUIRY on 0.70 confidence and had its chips
    # replaced with "View balance in app" — so the reply said one thing, the intent recorded
    # another, and the buttons offered a third. It also books every declined turn as banking
    # traffic, which is the metric that would hide this class of bug from you entirely.
    # Greet by name on the opening reply. Placed on the general rules path only: the specific
    # handlers above (balance, statement, card actions) return early and are transactional —
    # "Hi Kay — your card is now blocked" reads oddly, and those are rarely the first message.
    if customer is not None and is_first_turn:
        _profile = await _cached_account_profile(db, bank, customer, session)
        reply = _personalise_first_reply(
            reply, _profile.first_name if _profile and _profile.ok else None, True
        )

    # Nothing matched, but this bank has published something that does answer it. The KB was
    # only ever used to decorate a reply that had *already* matched an intent, so a question
    # the bank had documented but nobody had scripted — "what are your overdraft charges",
    # with the overdraft policy sitting in the knowledge base — fell through to the LLM, which
    # correctly refuses to speak for the bank. The bank's own words were one rank away and
    # never reached the customer.
    #
    # Only fires on an unresolved reply, so it can never override a matched intent, and only
    # on a chunk the encoder actually ranked as relevant (retrieval returns nothing when
    # nothing is similar). The passage is quoted, never paraphrased.
    if was_unresolved and chunks:
        passage = _rag_snippet(chunks)
        if passage:
            bank_label = (bank.tone_config or {}).get("bank_name") or "your bank"
            reply = (
                f"Here's what {bank_label} publishes on that:\n\n{passage}\n\n"
                "If that doesn't cover it, I can connect you with a human agent."
            )
            intent = "KB_ANSWER"
            suggested_actions = ["Talk to agent", "What can you do"]
            escalate = False
            # The message is answered now, so the LLM general-chat path must not also run:
            # it would replace the bank's own published wording with a generated reply.
            was_unresolved = False
            _log_care_event(
                {"kind": "care_reply", "source": "kb_fallback", "intent": "KB_ANSWER"}
            )

    if intent == "GENERAL_SUPPORT" and not _is_unresolved_reply(reply):
        pred_intent, pred_conf = _predict_intent_from_model(message, model_artifact_uri=model_artifact_uri)
        if pred_intent and pred_conf >= model_threshold and pred_intent in INTENT_ACTIONS:
            intent = pred_intent
            suggested_actions = INTENT_ACTIONS.get(intent, suggested_actions)

    assistant_msg = ChatMessage(
        session_id=session.id,
        role="assistant",
        content=reply,
        intent=intent,
        confidence=None,
    )
    db.add(assistant_msg)

    elapsed_ms = int((time.perf_counter() - t0) * 1000)

    # The facts a grounded follow-up may be answered from, gathered here because this is where
    # the customer, session and profile are in scope. Built only when the deterministic engine
    # failed to answer AND there is an identified customer — a resolved turn does not need it,
    # and paying for these queries on every message would be a latency tax on the common case.
    followup_facts: str | None = None
    if was_unresolved and customer is not None:
        try:
            followup_facts = await _build_followup_grounding(
                db, bank, customer, session, customer_ctx.get("profile")
            )
        except Exception:  # noqa: BLE001 - grounding is an enhancement, never a failure mode
            logger.warning("care_followup_grounding_failed", exc_info=True)

    return {
        "session_id": str(session_id),
        "intent": intent,
        "response": reply,
        "escalate_to_human": escalate,
        "suggested_actions": suggested_actions,
        "processing_time_ms": elapsed_ms,
        # True when the engine could not map the message to a banking intent (the
        # "Did you mean…"/out-of-scope fallback). handle_chat may then let the LLM
        # answer the general/non-banking message conversationally.
        "unresolved": was_unresolved,
        # Account facts read this turn, for the grounded follow-up path in handle_chat. Same
        # internal-handoff contract as _history below: underscore-prefixed and popped before the
        # result leaves handle_chat, so it never reaches the API response.
        "_followup_facts": followup_facts,
        # Conversation so far, handed to handle_chat for the general-chat path rather than
        # re-read from the database there. Underscore-prefixed and removed before the result
        # leaves handle_chat — it is an internal handoff, not part of the API response.
        "_history": history,
    }


def predict_intent_shadow(message: str, *, model_artifact_uri: str | None = None) -> Tuple[str | None, float]:
    return _predict_intent_from_model(message, model_artifact_uri=model_artifact_uri)

