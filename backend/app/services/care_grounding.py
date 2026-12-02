"""Grounded natural-language generation for banking customer care.

The deterministic care engine already decides *what* to say and computes every fact
from the database. This module only makes that answer sound human: Mistral is given the
customer's message, the structured facts the engine retrieved, and the engine's own
draft reply, and asked to rephrase — never to add information.

Why grounding rather than free generation: an unconstrained LLM in a bank will
eventually fabricate a balance, a transaction, or a policy, and the bank owns the
consequences. Here the model physically cannot invent account facts, because the only
facts it is given are the true ones, and the deterministic reply remains the fallback
and the source of truth.

Guardrails, in layers:
  1. System prompt forbids adding facts, numbers, advice or promises.
  2. Only whitelisted, already-retrieved facts are put in the prompt.
  3. Output is length-capped and post-validated; on any doubt we return None and the
     caller sends the deterministic reply verbatim.
"""
from __future__ import annotations

import re
import time
from typing import Any, Iterator, Optional

from app.config import settings
from app.observability import get_logger
from app.services.care_llm_client import get_care_llm

_logger = get_logger(__name__)

_SYSTEM = """You rephrase a bank's pre-approved reply so it sounds like a friendly human \
agent in a chat. You are a rephraser, not an advisor.

Rules:
- Use ONLY the given facts and draft. Never add numbers, amounts, IDs, fees or policies.
- No financial/legal advice. No promises not in the draft. Never ask for PIN/password.
- Keep every number from the draft exactly.
- Reply in ONE or TWO short sentences, warm and conversational. Not a formal letter — \
no "Dear customer", no sign-off. Just the answer."""

# Facts we are willing to expose to the model. Anything outside this set is dropped
# before the prompt is built, so a future careless caller cannot leak PII into the LLM.
_ALLOWED_FACT_KEYS = {
    "intent", "range", "transaction_count", "total_amount", "currency",
    "fraud_like_count", "decision", "transaction_id", "amount", "merchant",
    "merchant_category", "timestamp", "status", "model_decision", "outcome",
    "pdf_available", "escalate_to_human",
}

# Money/amount tokens. Compared by VALUE not text, so 250 == 250.00 == 250,00 and the
# model is free to reformat while still being caught if it invents a figure.
_NUM_RE = re.compile(r"\d[\d,]*\.?\d*")


def _filter_facts(facts: dict[str, Any] | None) -> dict[str, Any]:
    if not facts:
        return {}
    out: dict[str, Any] = {}
    for k, v in facts.items():
        if k in _ALLOWED_FACT_KEYS and v is not None and v != "":
            out[k] = v
    return out


def _numbers(text: str) -> set[float]:
    """Numeric values in the text, normalised so 250 and 250.00 compare equal."""
    vals: set[float] = set()
    for tok in _NUM_RE.findall(text or ""):
        try:
            vals.add(float(tok.replace(",", "")))
        except ValueError:
            continue
    return vals


def _validate(candidate: str, draft: str) -> bool:
    """Reject the rephrase if it invents figures or is implausibly long/empty.

    The safety-critical invariant is that the model introduces NO number that was not in
    the draft — that is what prevents a fabricated balance or amount. We deliberately do
    not require every draft number to survive: the model may legitimately reformat a date
    (2026-07-15 -> "July 15") or omit an incidental figure, and forcing exact equality
    would reject good rephrases and fall back to the stiffer template for no safety gain.
    """
    if not candidate or len(candidate) > max(400, len(draft) * 3):
        return False
    draft_nums = _numbers(draft)
    cand_nums = _numbers(candidate)
    # No invented numbers. Allow values below 10 (ordinals like "1 sentence", reformatted
    # date parts, "24/7") since those cannot express a fabricated money amount or ID.
    invented = {n for n in cand_nums - draft_nums if n >= 10}
    if invented:
        return False
    return True


_GENERAL_CHAT_SYSTEM = """You are a warm, friendly customer-care assistant for a bank, chatting with a \
customer. The customer has said something that is NOT a specific account/banking request \
(a greeting, small talk, a general or everyday question). Reply naturally in ONE to THREE \
short sentences, like a helpful human agent.

STRICT SAFETY RULES — these override everything:
- You have NO access to the customer's account, balance, transactions, cards, limits, or \
any personal data. NEVER state, guess, or imply any such figure or fact. If they ask about \
their own account, do not invent anything — warmly say you can help and invite them to ask \
about their balance, transactions, cards, or to reach a human agent.
- Give NO financial, investment, legal, or tax advice, and make NO promises on the bank's behalf.
- NEVER ask for, or mention needing, a PIN, password, OTP, verification code, or full card number.
- You do NOT know the date, the time, or any recent news or event. If a CURRENT DATE is \
given below, that is the only date you may state; otherwise say you're not sure and offer \
to help with their banking. NEVER guess a date, year, time, or recent event.
- NEVER describe, characterise, rate, compare or give facts or history about ANY bank, \
company or institution from your own knowledge — including the bank you work for. Do NOT \
claim to know, to be familiar with, or to have heard of one. If the customer names a bank \
or asks what it is like, say plainly that you can't speak to that, then offer what you can \
actually do for their account or to reach a human agent. If a BANK is named below, you may \
state that you are its assistant and nothing further about it.
- Keep it brief, friendly and conversational. No sign-offs, no "Dear customer"."""

# Phrases that must never appear in a general-chat reply: soliciting secrets is the one
# thing an attacker would most want the bot to say. If the model emits any of these we
# drop the whole reply and fall back to the safe deterministic message.
_UNSAFE_MARKERS = (
    "your pin", "your password", "your otp", "verification code", "card number",
    "share your", "send your", "enter your pin", "give me your",
)


def _validate_general_chat(candidate: str) -> bool:
    if not candidate or len(candidate) > 600:
        return False
    low = candidate.lower()
    if any(marker in low for marker in _UNSAFE_MARKERS):
        return False
    return True


# How many prior turns to replay to the model, and how much of each.
#
# These numbers are a latency budget, not a preference. Measured on the reference 8GB M3:
# prompt evaluation dominates a general-chat turn, and it scales with prompt length.
#
#   prompt                          tokens   time to first token
#   system only                        337   2.2s cold / 0.18s with the prefix cached
#   system + 6 turns x 500 chars      1569   9.9s
#
# The system prompt is byte-identical every turn, so llama.cpp keeps it in the KV cache and
# re-evaluates almost nothing. History sits after it, changes on every turn, and therefore
# invalidates the cache from that point on — which is where the ten seconds went. Replaying
# six turns of up to 500 characters, much of it transaction listings, bought the ability to
# resolve "the steps" and cost every customer ten seconds for it.
#
# Three turns of 220 characters is enough to resolve a follow-up, and is only sent when the
# message actually needs it (see _needs_history).
_GENERAL_CHAT_HISTORY_TURNS = 3
_GENERAL_CHAT_HISTORY_CHARS = 220

# Words and phrases that make a message depend on what came before. A message containing
# none of them, and long enough not to be an elliptical fragment, is self-contained: sending
# it history costs prompt-eval time and cannot change the answer.
_REFERRING_WORDS = {
    "it", "its", "that", "this", "those", "these", "them", "they", "their",
    "one", "ones", "same", "again", "more", "another", "other", "both",
    "he", "she", "him", "her", "there", "then",
}
_REFERRING_PHRASES = (
    "what about",
    "how about",
    "the steps",
    "go on",
    "carry on",
    "keep going",
    "tell me more",
    "say more",
    "explain",
    "why not",
    "as you said",
    "you said",
    "like you",
    "instead",
    "for example",
)


def _needs_history(user_message: str) -> bool:
    """True when the reply depends on earlier turns.

    Two ways to qualify. A very short message is almost always elliptical — "the steps",
    "and yesterday?", "how?" name nothing on their own. Otherwise a referring expression has
    to be present. "What is the capital of France?" and "tell me a short joke" qualify on
    neither, answer identically with or without history, and now skip it.
    """
    t = " ".join((user_message or "").lower().split())
    if not t:
        return False
    words = re.findall(r"[a-z']+", t)
    if len(words) <= 4:
        return True
    if any(w in _REFERRING_WORDS for w in words):
        return True
    return any(p in t for p in _REFERRING_PHRASES)


def maybe_general_chat(
    user_message: str,
    today: str | None = None,
    history: list[dict[str, str]] | None = None,
    bank_name: str | None = None,
) -> Optional[str]:
    """Answer a general / non-banking message conversationally with Mistral.

    Used only when the deterministic engine could not map the message to a banking intent
    (i.e. the "Did you mean…" / out-of-scope path). The model may answer freely on casual
    and general topics, but the system prompt forbids inventing any account fact, giving
    advice, or asking for credentials, and the output is safety-validated. Returns None
    (caller keeps the deterministic fallback) when the LLM is disabled/unavailable, errors,
    or the reply fails the safety check. Never raises.

    ``history`` is the conversation so far, and passing it is what makes a follow-up
    answerable. This path is reached precisely because the message did not match a banking
    intent, and the commonest reason for that is that it only makes sense in context: a
    customer told "I can help with the steps or connect you to an agent" replies "help me
    with the steps", which names no intent at all. Sent alone, the model could only ask which
    account they meant — it had not been shown the turn it was answering. The deterministic
    engine has always received this history; it simply was not forwarded here.
    """
    if not settings.care_llm_enabled:
        return None
    client = get_care_llm()
    if client is None or not client.available():
        return None
    msg = (user_message or "").strip()
    if not msg:
        return None
    try:
        # The model has no clock, so the caller supplies the real date in the tenant's
        # timezone. Without it Mistral answers "today's date" with a date from its training
        # data, stated with full confidence. Prompt assembly is shared with the streaming
        # variant so the two paths cannot drift apart on safety wording.
        messages = _build_general_chat_messages(msg, today, history, bank_name)

        result = client.generate_chat(
            messages,
            # 160 tokens is ~11s of decode on a laptop GPU and a general-chat reply is
            # meant to be one or two sentences, so the budget was being spent on length
            # the prompt already asks the model not to produce. 88 fits a two-sentence
            # reply with headroom and roughly halves the wait.
            max_tokens=min(settings.care_llm_max_tokens, 88),
            temperature=0.6,
        )
    except Exception as exc:  # noqa: BLE001
        _logger.error("care_general_chat_failed", error=str(exc))
        return None
    if result is None:
        return None
    candidate = result.text.strip().strip('"')
    if not _validate_general_chat(candidate):
        _logger.info("care_general_chat_rejected", latency_ms=result.latency_ms)
        return None
    _logger.info("care_general_chat_ok", latency_ms=result.latency_ms, tokens=result.tokens)
    return candidate


class CareGenerationRejected(Exception):
    """A partially streamed reply failed a safety check and must be abandoned."""


_EXPLAIN_SYSTEM = """You are a bank's customer-care assistant. The customer has just asked you \
to explain or expand on the message you sent a moment ago. Answer their follow-up in ONE or \
TWO short sentences, warmly, as a helpful human agent would.

STRICT RULES — these override everything:
- Explain ONLY what your previous message already said. You have no other information.
- NEVER state a balance, amount, date, transaction, card or account fact that is not already \
in your previous message. If the follow-up needs information you do not have, say you'll need \
to check and offer to look it up.
- No financial, investment, legal or tax advice. No promises on the bank's behalf.
- NEVER ask for a PIN, password, OTP, verification code or full card number.
- Do not repeat your previous message word for word — answer the question they actually asked."""

# Short follow-ups that are asking about the message just sent rather than starting a new
# topic. A customer who types "why" after being told nothing was found is asking *why nothing
# was found*, and routing that as a fresh intent produced the "Did you mean: share my otp /
# what is phishing" list — the assistant answering a question nobody asked.
_CONTINUATION_PATTERNS = (
    "why", "why not", "why is that", "why that", "why though", "how come", "how so",
    "what do you mean", "what does that mean", "meaning", "explain", "explain that",
    "clarify", "elaborate", "go on", "and", "so", "then what", "what next", "what now",
    "really", "are you sure", "you sure", "is that all", "thats it", "that all",
    "says who", "how", "what", "and then", "such as", "for example", "like what",
)

# Never treat these as a continuation even though they are short: each is a real instruction
# with its own handler, and stealing it would break that flow.
_CONTINUATION_BLOCKLIST = (
    "yes", "no", "ok", "okay", "cancel", "stop", "confirm", "sure", "yep", "nope",
    "block", "unblock", "balance", "statement", "pdf", "more", "next", "back",
)


def is_continuation_question(user_message: str) -> bool:
    """True when the message is asking about the assistant's previous turn.

    Deliberately restricted to *short* messages. A long message that happens to contain "why"
    is a new question with its own content, and the deterministic engine should route it
    normally.
    """
    t = " ".join(re.sub(r"[^a-z\s]", " ", (user_message or "").lower()).split())
    if not t:
        return False
    words = t.split()
    if len(words) > 5:
        return False
    if t in _CONTINUATION_BLOCKLIST or words[0] in _CONTINUATION_BLOCKLIST:
        return False
    if t in _CONTINUATION_PATTERNS:
        return True
    # "Why?", "how so", "explain that" — but not a new question that happens to open with the
    # same word. "How do I avoid scams" (five words) was read as "explain your last reply", and
    # with nothing before it the model explained its own draft and invented "your card ending
    # 2739 was used yesterday". A real continuation is short.
    if words[0] in ("explain", "clarify", "elaborate"):
        return True
    return words[0] in ("why", "how") and len(words) <= 3


def _build_explain_messages(
    user_message: str,
    last_assistant: str,
    last_user: str | None,
) -> list[dict[str, str]]:
    # The previous exchange is replayed as real turns rather than pasted into the system
    # prompt, so the model treats it as something *it* said and explains it, instead of
    # summarising a document it was handed.
    messages: list[dict[str, str]] = [{"role": "system", "content": _EXPLAIN_SYSTEM}]
    if last_user:
        messages.append({"role": "user", "content": last_user.strip()[:300]})
    messages.append({"role": "assistant", "content": last_assistant.strip()[:700]})
    messages.append({"role": "user", "content": (user_message or "").strip()[:200]})
    return messages


def _validate_explanation(candidate: str, grounding: str) -> bool:
    """An explanation may restate and reword, but never introduce a new figure.

    Same numeric rule as ``maybe_humanize_reply``: any number of 10 or more that is not in the
    message being explained is invented, and an invented number in a bank chat is the failure
    mode that matters. Small values are allowed through as ordinals and reformatted dates.
    """
    if not candidate or len(candidate) > 600:
        return False
    low = candidate.lower()
    if any(marker in low for marker in _UNSAFE_MARKERS):
        return False
    invented = {n for n in _numbers(candidate) - _numbers(grounding) if n >= 10}
    return not invented


def stream_explain_previous(
    user_message: str,
    last_assistant: str,
    last_user: str | None = None,
) -> Iterator[str]:
    """Stream an answer to "why?" / "what do you mean?" about the previous reply.

    Grounded strictly on ``last_assistant``: that text is the only thing the model is shown
    and the only thing it may explain, so this cannot become a back door for the LLM to state
    account facts. Withholds output until safe, exactly like ``stream_general_chat``, and
    raises ``CareGenerationRejected`` if the explanation invents a figure — in which case the
    caller keeps the deterministic reply.
    """
    if not settings.care_llm_enabled:
        return
    client = get_care_llm()
    if client is None or not client.available():
        return
    if not (user_message or "").strip() or not (last_assistant or "").strip():
        return

    messages = _build_explain_messages(user_message, last_assistant, last_user)
    acc = ""
    released = 0
    try:
        for piece in client.stream_chat(
            messages, max_tokens=min(settings.care_llm_max_tokens, 96), temperature=0.4
        ):
            acc += piece
            low = acc.lower()
            if any(marker in low for marker in _UNSAFE_MARKERS):
                raise CareGenerationRejected("unsafe marker in explanation")
            if len(acc) > 600:
                raise CareGenerationRejected("explanation exceeded length cap")
            safe_upto = len(acc) - _HOLDBACK_CHARS
            if safe_upto > released:
                out = acc[released:safe_upto]
                if released == 0:
                    out = out.lstrip().lstrip('"')
                released = safe_upto
                if out:
                    yield out
    except CareGenerationRejected:
        raise
    except Exception as exc:  # noqa: BLE001
        _logger.error("care_explain_stream_failed", error=str(exc))
        raise CareGenerationRejected("stream failed") from exc

    if not acc.strip():
        raise CareGenerationRejected("empty explanation")
    # The numeric check can only run on the finished text, so a rejection here means the
    # caller must retract what was already streamed — hence the reset event on that path.
    if not _validate_explanation(acc, last_assistant):
        _logger.info("care_explain_rejected", reason="invented_number")
        raise CareGenerationRejected("explanation introduced a figure not in the original")
    tail = acc[released:]
    if released == 0:
        tail = tail.lstrip().lstrip('"')
    tail = tail.rstrip().rstrip('"')
    if tail:
        yield tail


_ABOUT_PREVIOUS_SYSTEM = """You are a bank's customer-care assistant in a live conversation with a \
customer. You just said the message shown as your last turn. Now the customer has said something.

Decide which of these it is:
1. About your last message — asking which one, what, where, how far, what you meant, or to \
repeat or clarify part of it. Then answer it the way a person would in conversation: one or two \
short, natural sentences, picking out exactly the part they asked about. Do not start over and \
do not repeat the whole message.
2. A new request that nothing you have said in this conversation answers. Then reply with \
exactly: NEW_REQUEST
If the answer is anywhere in what you said earlier (a name, a distance, opening hours, an \
amount), it is type 1 — answer it.

STRICT RULES — these override everything:
- Use ONLY facts in your earlier messages in this conversation. NEVER state a balance, amount, \
date, distance, name, transaction, card or account detail that is not in them.
- No financial, investment, legal or tax advice. No promises on the bank's behalf.
- NEVER ask for a PIN, password, OTP, verification code or full card number.
- No lists, no markdown: this may be read aloud."""


def answer_about_previous(
    user_message: str,
    history: list[tuple[str, str]],
    heard: str | None = None,
) -> Optional[str]:
    """Answer a question about the reply just given, from that reply only.

    For the moment a person cuts in — "wait, which one is the closest?" — or asks for a part
    again. Without it the question was routed afresh and the assistant started the whole task
    over (a new ATM search, a new location request) instead of answering what was asked.

    Returns the answer, or None when it is a new request, the model is unavailable, or the
    answer fails validation (an invented figure) — in which case the caller routes normally.
    """
    if not settings.care_llm_enabled:
        return None
    from app.services import care_translate

    if not care_translate.available():
        return None
    # The last few exchanges, oldest first, ending on an assistant turn. More than one, because
    # follow-ups chain: "which is closest?" -> "how far is the second one?" is about the list two
    # replies back, not the one-line answer just given.
    turns = [(r, (c or "").strip()) for r, c in history if (c or "").strip()]
    if not (user_message or "").strip() or not turns or turns[-1][0] != "assistant":
        return None
    grounding = "\n\n".join(c for r, c in turns if r == "assistant")
    messages: list[dict[str, str]] = [{"role": "system", "content": _ABOUT_PREVIOUS_SYSTEM}]
    for role, content in turns:
        messages.append({"role": "assistant" if role == "assistant" else "user",
                         "content": content[:4000 if role == "assistant" else 300]})
    said = (user_message or "").strip()[:300]
    if heard is not None:
        # They cut in. What they had heard tells the model which part they are asking about,
        # and that anything after it was never heard at all.
        said = (f"(I interrupted you. I had only heard: \"{heard.strip()[-400:]}\")\n{said}"
                if heard.strip() else f"(I interrupted you before you said anything.)\n{said}")
    messages.append({"role": "user", "content": said})
    started = time.perf_counter()
    try:
        resp = care_translate._http().post("/chat/completions", json={
            "model": settings.care_followup_model,
            "messages": messages,
            "temperature": 0.2,
            "max_tokens": 120,
        })
        resp.raise_for_status()
        candidate = (resp.json()["choices"][0]["message"]["content"] or "").strip().strip('"').strip()
    except Exception as exc:  # noqa: BLE001
        _logger.error("care_about_previous_failed", error=str(exc))
        return None
    latency_ms = int((time.perf_counter() - started) * 1000)
    # A conversational answer, not the message again: one or two sentences, no list. A copy of
    # the reply is what the customer was trying to get past.
    if "\n" in candidate.strip() or len(candidate) > 320 or re.search(r"(^|\s)\d+\.\s", candidate):
        _logger.info("care_about_previous_rejected", reason="not_conversational")
        return None
    if not candidate or "NEW_REQUEST" in candidate.upper().replace(" ", "_"):
        _logger.info("care_about_previous_new_request")
        return None
    if not _validate_explanation(candidate, grounding):
        _logger.info("care_about_previous_rejected", reason="failed_validation")
        return None
    _logger.info("care_about_previous_ok", latency_ms=latency_ms)
    return candidate


def maybe_explain_previous(
    user_message: str,
    last_assistant: str,
    last_user: str | None = None,
) -> Optional[str]:
    """Non-streaming form of ``stream_explain_previous``. Returns None on any failure."""
    if not settings.care_llm_enabled:
        return None
    client = get_care_llm()
    if client is None or not client.available():
        return None
    if not (user_message or "").strip() or not (last_assistant or "").strip():
        return None
    try:
        result = client.generate_chat(
            _build_explain_messages(user_message, last_assistant, last_user),
            max_tokens=min(settings.care_llm_max_tokens, 96),
            temperature=0.4,
        )
    except Exception as exc:  # noqa: BLE001
        _logger.error("care_explain_failed", error=str(exc))
        return None
    if result is None:
        return None
    candidate = result.text.strip().strip('"')
    if not _validate_explanation(candidate, last_assistant):
        _logger.info("care_explain_rejected", reason="failed_validation")
        return None
    _logger.info("care_explain_ok", latency_ms=result.latency_ms)
    return candidate


# Longest unsafe marker, used as the hold-back window below. Computed rather than hardcoded
# so adding a longer marker to _UNSAFE_MARKERS cannot silently open a gap.
_HOLDBACK_CHARS = max(len(m) for m in _UNSAFE_MARKERS)


# ── Grounded follow-ups ────────────────────────────────────────────────────────────────────
# The gap this fills: a follow-up the deterministic handlers can't parse used to fall through to
# general chat, whose prompt correctly insists it has NO account access — so a customer asking
# "which case is under review?" about a case the assistant had itself just mentioned was told
# "I'm not sure which case you're referring to". The information existed; the path to it didn't.
#
# So this path gets the facts, and only the facts: a block of rows read out of the database this
# turn. The model's job is to answer the question *from* that block — pick the right row, compare
# two, say which is still open — not to know anything. That is a reading-comprehension task, and
# the validator below enforces it numerically: every figure of 10 or more must already appear in
# the block, so an amount, a date or a transaction id cannot be invented. The failure mode of a
# bank assistant is a confident number that came from nowhere.
_FOLLOWUP_SYSTEM = """You are a bank's customer-care assistant. Answer the customer's follow-up \
question using ONLY the FACTS below, which were just read from the bank's own systems.

STRICT RULES — these override everything:
- Every figure, date, amount, status and transaction id you state MUST appear verbatim in FACTS. \
NEVER calculate, estimate, infer or round one.
- If FACTS does not contain the answer, say plainly that you don't have it and offer to connect \
them to a human agent. Do NOT guess and do NOT apologise at length.
- NEVER promise when a review, refund or investigation will finish, and never say a case will be \
resolved or money returned. You may say an analyst is reviewing it and the outcome gets recorded.
- Do NOT give financial, investment, legal or tax advice, and make NO promises for the bank.
- NEVER ask for a PIN, password, OTP, verification code or full card number.
- Never mention risk scores, model confidence, or how the fraud system works internally. Say \
what was decided (held for a check, blocked), not how it was computed.
- Two or three short sentences, warm and plain. Do not re-list everything in FACTS — answer the \
question that was asked. No sign-offs."""


def _build_followup_messages(
    user_message: str,
    facts_block: str,
    last_assistant: str | None,
) -> list[dict[str, str]]:
    """System + facts, then the real exchange so pronouns resolve.

    The facts go in the system turn because they are instructions about what may be said, not
    something the customer wrote. The previous assistant turn is replayed as an assistant turn so
    "it", "that one" and "the second" attach to the list the customer is actually looking at.
    """
    system = _FOLLOWUP_SYSTEM + "\n\nFACTS:\n" + facts_block.strip()
    messages: list[dict[str, str]] = [{"role": "system", "content": system}]
    if last_assistant:
        messages.append({"role": "assistant", "content": last_assistant.strip()[:700]})
    messages.append({"role": "user", "content": (user_message or "").strip()[:300]})
    return messages


def _validate_followup(candidate: str, grounding: str) -> bool:
    """Same numeric contract as ``_validate_explanation``, against the facts block.

    ``grounding`` here is the facts block plus the previous reply, so a follow-up may restate a
    figure the customer can already see. Anything else numeric is invented and the whole reply is
    dropped in favour of the deterministic one.
    """
    if not candidate or len(candidate) > 700:
        return False
    low = candidate.lower()
    if any(marker in low for marker in _UNSAFE_MARKERS):
        return False
    # Promising an outcome or a deadline is the other way this path could do real damage: it is
    # not a number, so the numeric rule cannot catch it.
    for phrase in (
        "will be resolved",
        "will be refunded",
        "will be returned",
        "guarantee",
        "i promise",
        "within 24 hours",
        "by tomorrow",
        "resolved shortly",
    ):
        if phrase in low:
            return False
    # The engine's rule is that a customer hears the decision, never the score — and the facts
    # block omits scores precisely so this path cannot repeat one. Any score in the answer is
    # therefore invented by definition, however plausible it looks.
    if any(p in low for p in ("risk score", "model score", "confidence score", "fraud score")):
        return False
    grounded_numbers = _numbers(grounding)
    # Counts are the exception to the >= 10 rule below. "3 cases are open" when one is open is
    # both wrong and small, and a count is the figure a customer is most likely to repeat back
    # to an agent. So any number attached to a countable noun must be in the facts.
    for match in re.finditer(
        r"(\d{1,3})\s+(?:open\s+|flagged\s+|other\s+)?"
        r"(cases?|transactions?|payments?|alerts?|disputes?|cards?)\b",
        low,
    ):
        try:
            value = float(match.group(1))
        except ValueError:
            continue
        if value not in grounded_numbers:
            return False
    invented = {n for n in _numbers(candidate) - grounded_numbers if n >= 10}
    return not invented


def maybe_grounded_followup(
    user_message: str,
    facts_block: str,
    last_assistant: str | None = None,
) -> Optional[str]:
    """Answer a follow-up from ``facts_block``, or None if it can't be done safely."""
    if not settings.care_llm_enabled:
        return None
    client = get_care_llm()
    if client is None or not client.available():
        return None
    if not (user_message or "").strip() or not (facts_block or "").strip():
        return None
    try:
        result = client.generate_chat(
            _build_followup_messages(user_message, facts_block, last_assistant),
            max_tokens=min(settings.care_llm_max_tokens, 160),
            temperature=0.2,
        )
    except Exception as exc:  # noqa: BLE001
        _logger.error("care_followup_failed", error=str(exc))
        return None
    if result is None:
        return None
    candidate = result.text.strip().strip('"')
    grounding = facts_block + "\n" + (last_assistant or "")
    if not _validate_followup(candidate, grounding):
        _logger.info("care_followup_rejected", reason="failed_validation")
        return None
    _logger.info("care_followup_ok", latency_ms=result.latency_ms)
    return candidate


def stream_grounded_followup(
    user_message: str,
    facts_block: str,
    last_assistant: str | None = None,
) -> Iterator[str]:
    """Streaming form. Raises ``CareGenerationRejected`` so the caller can retract and fall back."""
    if not settings.care_llm_enabled:
        return
    client = get_care_llm()
    if client is None or not client.available():
        return
    if not (user_message or "").strip() or not (facts_block or "").strip():
        return

    messages = _build_followup_messages(user_message, facts_block, last_assistant)
    acc = ""
    released = 0
    try:
        for piece in client.stream_chat(
            messages, max_tokens=min(settings.care_llm_max_tokens, 160), temperature=0.2
        ):
            acc += piece
            low = acc.lower()
            if any(marker in low for marker in _UNSAFE_MARKERS):
                raise CareGenerationRejected("unsafe marker in follow-up")
            if len(acc) > 700:
                raise CareGenerationRejected("follow-up exceeded length cap")
            safe_upto = len(acc) - _HOLDBACK_CHARS
            if safe_upto > released:
                out = acc[released:safe_upto]
                if released == 0:
                    out = out.lstrip().lstrip('"')
                released = safe_upto
                if out:
                    yield out
    except CareGenerationRejected:
        raise
    except Exception as exc:  # noqa: BLE001
        _logger.error("care_followup_stream_failed", error=str(exc))
        raise CareGenerationRejected("stream failed") from exc

    if not acc.strip():
        raise CareGenerationRejected("empty follow-up")
    # The numeric and promise checks can only run on the finished text, so a rejection here
    # retracts what was already streamed — the reset event exists for exactly this.
    if not _validate_followup(acc, facts_block + "\n" + (last_assistant or "")):
        _logger.info("care_followup_rejected", reason="invented_or_promised")
        raise CareGenerationRejected("follow-up introduced a figure or a promise")
    tail = acc[released:]
    if released == 0:
        tail = tail.lstrip().lstrip('"')
    tail = tail.rstrip().rstrip('"')
    if tail:
        yield tail


def _build_general_chat_messages(
    user_message: str,
    today: str | None,
    history: list[dict[str, str]] | None,
    bank_name: str | None = None,
) -> list[dict[str, str]]:
    system = _GENERAL_CHAT_SYSTEM
    if today:
        system = f"{system}\n\nCURRENT DATE: {today}"
    # Which bank this assistant belongs to. Without it the model had no idea who it worked
    # for, so "do you know FNB" was answered from training data about a similarly-named
    # institution — it replied "Yes, I'm familiar with FNB", then refused to expand, because
    # the safety rules correctly stop it speaking for the bank. Naming the tenant here lets it
    # answer "who are you" truthfully and makes the refusal above consistent instead of
    # self-contradictory.
    if bank_name:
        system = f"{system}\n\nBANK: You are the customer-care assistant for {bank_name}."
    messages: list[dict[str, str]] = [{"role": "system", "content": system}]
    # History is replayed only for a message that cannot be answered without it. See
    # _GENERAL_CHAT_HISTORY_TURNS for why this is a latency decision.
    if history and _needs_history(user_message):
        for turn in history[-_GENERAL_CHAT_HISTORY_TURNS:]:
            role = (turn.get("role") or "").strip().lower()
            content = (turn.get("content") or "").strip()
            # Only the two roles the model understands, and never a second system turn:
            # anything else here would be a way to smuggle instructions past the prompt above.
            if role in ("user", "assistant") and content:
                messages.append({"role": role, "content": content[:_GENERAL_CHAT_HISTORY_CHARS]})
    messages.append({"role": "user", "content": (user_message or "").strip()[:500]})
    return messages


def stream_general_chat(
    user_message: str,
    today: str | None = None,
    history: list[dict[str, str]] | None = None,
    bank_name: str | None = None,
) -> Iterator[str]:
    """Stream a general-chat reply, withholding text until it is known to be safe.

    Streaming and output validation are in tension: ``maybe_general_chat`` can inspect the
    whole reply and discard it, but text already sent to a customer cannot be recalled. So
    this does not validate after the fact — it validates *before releasing*.

    Each token is appended to a buffer and the whole accumulated reply is re-scanned for the
    unsafe markers. Only the portion older than ``_HOLDBACK_CHARS`` is released; the tail is
    held back, so a marker that straddles the boundary is still caught while its second half
    is unreleased. If a marker appears, or the reply runs past the length cap, this raises
    ``CareGenerationRejected`` and the caller replaces the whole message with the
    deterministic reply rather than leaving a half-written unsafe one on screen.

    Yields nothing at all when the LLM is off or unavailable, exactly like the non-streaming
    version, so the caller's fallback path is unchanged.
    """
    if not settings.care_llm_enabled:
        return
    client = get_care_llm()
    if client is None or not client.available():
        return
    if not (user_message or "").strip():
        return

    messages = _build_general_chat_messages(user_message, today, history, bank_name)
    acc = ""
    released = 0
    try:
        for piece in client.stream_chat(
            messages,
            max_tokens=min(settings.care_llm_max_tokens, 88),
            temperature=0.6,
        ):
            acc += piece
            low = acc.lower()
            if any(marker in low for marker in _UNSAFE_MARKERS):
                _logger.info("care_general_chat_stream_rejected", reason="unsafe_marker")
                raise CareGenerationRejected("unsafe marker in generated reply")
            if len(acc) > 600:
                _logger.info("care_general_chat_stream_rejected", reason="too_long")
                raise CareGenerationRejected("generated reply exceeded length cap")
            safe_upto = len(acc) - _HOLDBACK_CHARS
            if safe_upto > released:
                out = acc[released:safe_upto]
                if released == 0:
                    # The non-streaming path strips leading whitespace and a wrapping quote
                    # from the finished reply. Streaming cannot retract what it has sent, so
                    # the same tidy-up has to happen on the first release instead.
                    out = out.lstrip().lstrip('"')
                released = safe_upto
                if out:
                    yield out
    except CareGenerationRejected:
        raise
    except Exception as exc:  # noqa: BLE001 - a broken stream must not break the endpoint
        _logger.error("care_general_chat_stream_failed", error=str(exc))
        raise CareGenerationRejected("stream failed") from exc

    if not acc.strip():
        raise CareGenerationRejected("empty reply")
    # Drain the hold-back. Nothing new can arrive, so the tail is final and already scanned.
    tail = acc[released:]
    if released == 0:
        tail = tail.lstrip().lstrip('"')
    tail = tail.rstrip().rstrip('"')
    if tail:
        yield tail


_INTENT_ROUTER_SYSTEM = """You classify a bank customer's message into one intent.

Rules:
- Reply with ONE intent id from the list, exactly as written, and nothing else.
- If the message does not clearly belong to any of them, reply with: NONE
- Never invent an id that is not in the list.
- Never answer the customer's question. You are only labelling the message.
- If the message reports money taken, missing, unrecognised, or a payment the customer
  did not make, that is a fraud dispute — not a request to view transactions."""


def classify_intent_llm(
    user_message: str,
    intent_ids: list[str],
    history: list[dict[str, str]] | None = None,
) -> Optional[str]:
    """Ask the model which configured intent a message belongs to.

    Reached only after phrase matching and the TF-IDF classifier have both failed, i.e. the
    turn that would otherwise become "Did you mean one of these?". The model returns a label
    from ``intent_ids`` and the caller sends that intent's curated answer verbatim, so this
    chooses a route and never authors a banking reply.

    Returns None when the LLM is off or unavailable, when it answers NONE, or when it returns
    anything that is not exactly one of the supplied ids — including an id it invented. In
    every one of those cases the caller keeps the behaviour it had before this existed.

    The temperature is 0: this is a lookup, and the same sentence should not route two ways
    on two days.
    """
    if not settings.care_llm_enabled or not settings.care_llm_intent_router_enabled:
        return None
    if not intent_ids:
        return None
    client = get_care_llm()
    if client is None or not client.available():
        return None
    msg = (user_message or "").strip()
    if not msg:
        return None

    allowed = {i.strip() for i in intent_ids if i and i.strip()}
    listing = "\n".join(sorted(allowed))
    user_content = f"Intent ids:\n{listing}\n\nMessage:\n{msg[:500]}\n\nIntent id:"

    messages = [{"role": "system", "content": _INTENT_ROUTER_SYSTEM}]
    # One prior turn is enough to resolve a follow-up ("that one", "yes the second") without
    # giving the model room to drift onto an older topic.
    for turn in (history or [])[-2:]:
        role = (turn.get("role") or "").strip().lower()
        content = (turn.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content[:300]})
    messages.append({"role": "user", "content": user_content})

    try:
        result = client.generate_chat(
            messages,
            # An id is a handful of tokens. Anything longer means the model started writing
            # prose instead of labelling, and the validation below will reject it anyway.
            max_tokens=16,
            temperature=0.0,
        )
    except Exception as exc:  # noqa: BLE001
        _logger.error("care_intent_router_failed", error=str(exc))
        return None
    if result is None:
        return None

    # Take the first bare token and require an exact match against the configured ids.
    # Substring or fuzzy matching here would let "not FRAUD_DISPUTE" or a hallucinated
    # "FRAUD_DISPUTE_V2" through, and the caller would then answer with somebody's else's
    # script — the one outcome worse than showing "Did you mean...?".
    raw = (result.text or "").strip().strip('"').strip("`")
    candidate = re.split(r"[\s,.:;\n]+", raw)[0].strip().upper() if raw else ""
    if not candidate or candidate == "NONE":
        _logger.info("care_intent_router_none", latency_ms=result.latency_ms)
        return None
    if candidate not in allowed:
        _logger.info(
            "care_intent_router_rejected", candidate=candidate[:40], latency_ms=result.latency_ms
        )
        return None
    _logger.info("care_intent_router_ok", intent=candidate, latency_ms=result.latency_ms)
    return candidate


def maybe_humanize_reply(
    user_message: str,
    draft_reply: str,
    facts: dict[str, Any] | None = None,
) -> Optional[str]:
    """Return a natural-language rephrase of ``draft_reply`` grounded in ``facts``.

    Returns None (caller uses draft_reply as-is) when the LLM is disabled/unavailable,
    errors, or produces output that fails the grounding checks. Never raises.
    """
    if not settings.care_llm_enabled:
        return None
    client = get_care_llm()
    if client is None or not client.available():
        return None
    if not draft_reply or not draft_reply.strip():
        return None

    safe_facts = _filter_facts(facts)
    fact_lines = "\n".join(f"- {k}: {v}" for k, v in safe_facts.items()) or "- (none)"
    user = (
        f"CUSTOMER MESSAGE:\n{user_message.strip()[:500]}\n\n"
        f"FACTS (the only information you may use):\n{fact_lines}\n\n"
        f"DRAFT (rephrase this; keep every fact and number exactly):\n{draft_reply.strip()}\n\n"
        "Rewrite the DRAFT as a natural reply to the customer."
    )
    try:
        result = client.generate_chat(
            [{"role": "system", "content": _SYSTEM}, {"role": "user", "content": user}],
            max_tokens=min(settings.care_llm_max_tokens, 120),
        )
    except Exception as exc:  # noqa: BLE001
        _logger.error("care_grounding_failed", error=str(exc))
        return None
    if result is None:
        return None
    candidate = result.text.strip().strip('"')
    if not _validate(candidate, draft_reply):
        _logger.info(
            "care_grounding_rejected",
            reason="failed_number_or_length_check",
            latency_ms=result.latency_ms,
        )
        return None
    _logger.info("care_grounding_ok", latency_ms=result.latency_ms, tokens=result.tokens)
    return candidate


# ── Query expansion ───────────────────────────────────────────────────────────────────────
# The knowledge base is matched by meaning, not keywords, so paraphrases usually work on their own.
# What defeats it is vocabulary the corpus never uses: "how do I transact on this app" scored 0.312
# against a 0.45 threshold while the answer — the transfer instructions — sat right there, because
# no document says "transact".
#
# The fix is to look the question up in the corpus's own words rather than to keep rewriting the
# corpus. Note what this does and does not touch: it changes ONLY the string used for retrieval.
# The reply is still the bank's published wording, quoted verbatim, so a bad expansion costs a
# missed lookup and can never put words in the bank's mouth. That is what makes it safe to let a
# model loose on this step and nowhere near the answer.
_EXPAND_SYSTEM = """You rewrite a bank customer's question into the phrasing a bank's own help \
documents would use, so it can be looked up.

Rules:
- Reply with 1 to 3 alternative phrasings, one per line, and nothing else. No numbering, no commentary.
- Keep the customer's meaning exactly. Do not answer the question, and do not add detail they did \
not give.
- Prefer the plain banking words a bank writes: transfer, payment, deposit, statement, balance, \
card, overdraft, dispute, limit.
- If the question is already plainly worded, repeat it unchanged as the single line."""

# A short cap: this runs before retrieval, so it is latency the customer waits through on a turn
# that has already failed to match anything.
_EXPAND_MAX_TOKENS = 60


def expand_query(user_message: str) -> list[str]:
    """Alternative phrasings to retrieve with, or [] if the model is off or unhelpful.

    Returns only the rewrites; the caller keeps searching the original too, because the original is
    right more often than not and the rewrite is a second chance, never a replacement.
    """
    text = (user_message or "").strip()
    if not settings.care_llm_enabled or not text or len(text) > 300:
        return []
    client = get_care_llm()
    if client is None or not client.available():
        return []
    try:
        result = client.generate_chat(
            [
                {"role": "system", "content": _EXPAND_SYSTEM},
                {"role": "user", "content": text},
            ],
            max_tokens=_EXPAND_MAX_TOKENS,
            temperature=0.3,
        )
    except Exception as exc:  # noqa: BLE001 - a failed expansion just means no second chance
        _logger.info("care_query_expansion_failed", error=str(exc)[:200])
        return []
    if result is None:
        return []

    out: list[str] = []
    for line in (result.text or "").splitlines():
        candidate = line.strip().strip("-•\"' ").strip()
        # Drop numbering the model adds despite being asked not to.
        candidate = re.sub(r"^\d+[.)]\s*", "", candidate)
        if not candidate or len(candidate) > 200:
            continue
        if candidate.lower() == text.lower() or candidate in out:
            continue
        out.append(candidate)
        if len(out) >= 3:
            break
    if out:
        _logger.info("care_query_expansion_ok", variants=len(out), latency_ms=result.latency_ms)
    return out
