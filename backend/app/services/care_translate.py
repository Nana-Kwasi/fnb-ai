"""Answering a customer in the language they wrote in, without rewriting the bank's answers.

The care engine is English. Its intent rules, its knowledge base and its templates are all
English, and making it multilingual would mean maintaining every rule three times over and
re-validating the routing in each language. So the engine stays as it is and the language is
handled at the edges: translate the question in, run the English engine, translate the answer
out. What the bank's compliance team signed off is still what gets said; it is just said in
French or Portuguese.

Three things this has to get right, in order:

  * **Numbers and references survive exactly.** A translator that renders GHS 2,500.00 as
    "2 500,00" has localised it correctly and broken it: the customer quotes that figure back,
    an agent searches for it, and it is not what the ledger holds. The prompt forbids
    reformatting and the result is checked against the source before it is used.
  * **A failure degrades to English, never to nothing.** If the translator is down the customer
    gets the English answer, which is worse than French and far better than an error.
  * **It costs English speakers nothing.** Detection is local, so a message in English never
    touches this module at all.
"""
from __future__ import annotations

import re
import threading
from collections import OrderedDict
from typing import Iterator

import httpx

from app.config import settings
from app.observability import get_logger
from app.services.care_language import EN, name_for

logger = get_logger(__name__)

_CACHE_MAX = 512
#: Translations of identical text, keyed by (language, text). Most replies are templates, so the
#: same sentences recur constantly and the second customer to ask about fees pays nothing.
_cache: "OrderedDict[tuple[str, str], str]" = OrderedDict()
_cache_lock = threading.Lock()

_client: httpx.Client | None = None
_client_lock = threading.Lock()


def available() -> bool:
    return bool(
        settings.care_translate_enabled
        and settings.care_llm_base_url
        and settings.care_llm_api_key
    )


def _http() -> httpx.Client:
    """One client, kept. A fresh TLS handshake per translation would cost more than the model."""
    global _client
    with _client_lock:
        if _client is None:
            _client = httpx.Client(
                base_url=settings.care_llm_base_url.rstrip("/"),
                headers={
                    "Authorization": f"Bearer {settings.care_llm_api_key}",
                    "Content-Type": "application/json",
                },
                timeout=settings.care_translate_timeout_seconds,
            )
        return _client


_TO_EN = (
    "Translate the user's message into English. Reply with the translation and nothing else. "
    "Do not answer the message, do not explain it, do not add greetings. Keep every number, "
    "amount, currency code and reference code exactly as written."
)


def _to_language_prompt(language: str) -> str:
    """The outbound prompt.

    The first version asked only for a faithful translation, and got a literal one. "That's live
    from your account right now" came back as "Isso é ao vivo da sua conta" in Portuguese and
    "C'est en direct de votre compte" in French — in both languages that is *live* as in a
    television broadcast, not a figure that is current. Word-accurate and wrong.

    So the instruction is now to translate the meaning the way a bank writing in that language
    would put it, with the banking idiom named as the specific trap it is. The fidelity rules
    about numbers stay exactly as strict: freedom over wording, none at all over figures.
    """
    return (
        f"You are translating messages from a bank's assistant to its customer into {language}. "
        "Reply with the translation and nothing else. Do not answer it, do not explain it.\n"
        "Rules:\n"
        f"- Write it the way a {language}-speaking bank would write to a customer. Translate the "
        "meaning, not the words. An English banking idiom must become the natural "
        f"{language} equivalent, never a literal rendering: \"live from your account\" means the "
        "figure is current, not a broadcast.\n"
        "- Keep every number, amount, currency code and reference code character for character. "
        "Do not reformat them. GHS 2,500.00 stays GHS 2,500.00, never 2 500,00.\n"
        "- Keep reference codes such as FNB-7K8CW unchanged.\n"
        "- Keep markdown formatting (**bold**) and bullet characters where they appear.\n"
        "- Keep line breaks."
    )


_REF_RE = re.compile(r"\b[A-Z]{2,5}-[A-Z0-9]{4,10}\b")

# An amount: digits with optional thousands groups and a decimal part. The decimal part is what
# makes it an amount rather than a year, a time or a card tail, and it is the only thing a
# translator ever reformats.
#
# The previous pattern allowed a run of digits to span separators *and spaces*, so in
# "27 Aug 2026, 10:00 GMT" it matched "2026, 10" as a single number worth 2026.1 — a year and a
# time swallowed together. Restoring against that mangled the timestamps in a transaction list:
# "10:00" came back as "10:0" and "09:30" as "09:0030". Requiring a decimal part, and never
# crossing whitespace at the boundaries, removes the whole class of error.
_AMOUNT_RE = re.compile(
    r"\d{1,3}(?:[.,\u00a0\u202f ]\d{3})+[.,]\d{1,2}"   # 77,000.00 · 77.000,00 · 77 000,00
    r"|\d+[.,]\d{1,2}(?!\d)"                            # 500.00 · 500,00
)
#: Plain digit runs — years, times, card tails, counts. Checked, never rewritten.
_INT_RE = re.compile(r"\d+")


def _as_value(raw: str) -> str | None:
    """A number's value, independent of how the locale writes it.

    This is the difference between catching corruption and picking a fight with correct
    translation. "GHS 3,590.00" rendered into Portuguese as "3.590,00" is the same money written
    the way Portuguese writes it; rejecting that sent every balance answer back to English. What
    must still be caught is 3,590.00 becoming 3,690.00 or disappearing.

    So both conventions are parsed to a single value and compared on that. Whichever of "." and
    "," appears last is the decimal separator, which is what distinguishes 3.590,00 from
    3,590.00; a separator appearing only in groups of three is a thousands mark.
    """
    t = re.sub(r"[\s\u00a0\u202f]", "", raw or "")
    if not t or not any(c.isdigit() for c in t):
        return None
    last_dot, last_comma = t.rfind("."), t.rfind(",")
    if last_dot == -1 and last_comma == -1:
        digits = t
    else:
        sep = "." if last_dot > last_comma else ","
        head, _, tail = t.rpartition(sep)
        # A trailing group of exactly three digits is a thousands separator, not a decimal.
        if len(tail) == 3 and head.replace(".", "").replace(",", "").isdigit() and "," not in tail:
            digits = re.sub(r"[.,]", "", t)
        else:
            digits = re.sub(r"[.,]", "", head) + "." + tail
    try:
        v = float(digits)
    except ValueError:
        return None
    # Normalised so 2500 and 2500.00 are the same figure.
    return f"{v:.2f}".rstrip("0").rstrip(".")


def _critical_tokens(text: str) -> tuple[set[str], set[str]]:
    """(reference codes, figures) — codes compared literally, figures by value.

    Amounts are taken out before the plain integers are scanned, so the "77", "000" and "00"
    inside "77,000.00" are not counted as three separate numbers that must survive.
    """
    body = _REF_RE.sub(" ", text or "")
    refs = {m.group(0).upper() for m in _REF_RE.finditer(text or "")}
    nums: set[str] = set()
    for m in _AMOUNT_RE.finditer(body):
        v = _as_value(m.group(0))
        if v is not None:
            nums.add(v)
    for m in _INT_RE.finditer(_AMOUNT_RE.sub(" ", body)):
        nums.add(m.group(0).lstrip("0") or "0")
    return refs, nums


def _restore_source_numbers(source: str, translated: str) -> str:
    """Rewrite every figure in the translation back to exactly how the source wrote it.

    Instructing the model not to reformat works most of the time, which is another way of saying
    it fails some of the time — and it failed inconsistently, so the same balance appeared as
    "3,590.00" in one reply and "3.590,00" in the next. Localising an amount is not wrong in
    itself, but the app renders GHS 3,590.00 on every other screen, and a customer should not
    have to work out whether the chat is showing them a different number or the same one
    punctuated differently.

    So the model may word the sentence however that language words it, and the figures are put
    back by code. Matching is by value, not by spelling, which is what lets "3.590,00" be
    recognised as the same money as "3,590.00". A number in the translation that has no
    counterpart in the source is left alone: it is not ours to rewrite.
    """
    if not source or not translated:
        return translated

    # Reference codes are excluded from both sides — they contain digits but are not numbers,
    # and they are already checked literally by _faithful.
    # Only amounts are restored. A year, a time or a card tail is a plain digit run that no
    # translator reformats, and rewriting those is how timestamps got corrupted.
    by_value: dict[str, str] = {}
    for m in _AMOUNT_RE.finditer(_REF_RE.sub(" ", source)):
        raw = m.group(0).strip()
        v = _as_value(raw)
        if v is not None:
            by_value.setdefault(v, raw)
    if not by_value:
        return translated

    # Masked so a replacement can never land inside a reference code.
    masked: list[str] = []

    def _mask(m: "re.Match[str]") -> str:
        masked.append(m.group(0))
        return f"\x00{len(masked) - 1}\x00"

    body = _REF_RE.sub(_mask, translated)

    def _swap(m: "re.Match[str]") -> str:
        raw = m.group(0)
        stripped = raw.strip()
        v = _as_value(stripped)
        if v is None:
            return raw
        original = by_value.get(v)
        if original is None or original == stripped:
            return raw
        # Keep whatever spacing sat around the number in the translation.
        return raw.replace(stripped, original, 1)

    body = _AMOUNT_RE.sub(_swap, body)
    return re.sub(r"\x00(\d+)\x00", lambda m: masked[int(m.group(1))], body)


def _faithful(source: str, translated: str) -> bool:
    """Whether every reference and every figure in the source survived the translation.

    Checked rather than trusted. These models follow the instruction almost always, and "almost
    always" is not a standard to apply to somebody's balance.
    """
    s_refs, s_nums = _critical_tokens(source)
    t_refs, t_nums = _critical_tokens(translated)
    missing_refs = s_refs - t_refs
    missing_nums = s_nums - t_nums
    if missing_refs or missing_nums:
        logger.warning(
            "translation_dropped_tokens",
            refs=sorted(missing_refs)[:3], numbers=sorted(missing_nums)[:3],
        )
        return False
    return True


def _chat(system: str, user: str, *, stream: bool = False):
    payload = {
        "model": settings.care_translate_model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        # Zero: a translator that paraphrases is a translator that has invented something.
        "temperature": 0,
        "max_tokens": 900,
        "stream": stream,
    }
    if not stream:
        r = _http().post("/chat/completions", json=payload)
        r.raise_for_status()
        return (r.json()["choices"][0]["message"]["content"] or "").strip()

    def gen() -> Iterator[str]:
        import json as _json

        with _http().stream("POST", "/chat/completions", json=payload) as resp:
            resp.raise_for_status()
            for line in resp.iter_lines():
                if not line or not line.startswith("data:"):
                    continue
                data = line[len("data:"):].strip()
                if data == "[DONE]":
                    return
                try:
                    obj = _json.loads(data)
                except ValueError:
                    continue
                piece = ((obj.get("choices") or [{}])[0].get("delta") or {}).get("content") or ""
                if piece:
                    yield piece

    return gen()


def to_english(text: str) -> str:
    """The customer's message in English, or the original if it cannot be translated.

    Returning the original on failure is deliberate: the engine will probably fail to route it
    and fall back to the knowledge base, which is a poor answer. An exception here would be no
    answer at all.
    """
    if not text or not text.strip() or not available():
        return text
    try:
        out = _chat(_TO_EN, text)
        return out or text
    except Exception as exc:  # noqa: BLE001
        logger.warning("translation_inbound_failed", error=str(exc)[:200])
        return text


def from_english(text: str, language_code: str) -> str | None:
    """A finished English reply in the customer's language, or None to send it as English.

    None rather than a raised error, and None rather than a partial translation: the caller's
    fallback is the English text, which is always correct, and a half-translated banking answer
    is not something to put in front of anybody.
    """
    if not text or not text.strip() or language_code == EN or not available():
        return None
    key = (language_code, text)
    with _cache_lock:
        hit = _cache.get(key)
        if hit is not None:
            _cache.move_to_end(key)
            return hit
    try:
        out = _chat(_to_language_prompt(name_for(language_code)), text)
    except Exception as exc:  # noqa: BLE001
        logger.warning("translation_outbound_failed", error=str(exc)[:200])
        return None
    if not out:
        return None
    # Figures back to the app's own formatting first, then checked. Checking before the restore
    # would be checking something the customer never sees.
    out = _restore_source_numbers(text, out)
    if not _faithful(text, out):
        return None
    with _cache_lock:
        _cache[key] = out
        while len(_cache) > _CACHE_MAX:
            _cache.popitem(last=False)
    return out


def phrases(items: list[str], language_code: str) -> list[str]:
    """The chip labels, translated together so they cost one call rather than three.

    Sent as a numbered list and split back apart. If the shape of the answer does not match what
    was sent, the English labels are kept — a chip that says something different from what it
    does is worse than a chip in the wrong language.
    """
    if not items or language_code == EN or not available():
        return items
    numbered = "\n".join(f"{i+1}. {s}" for i, s in enumerate(items))
    system = (
        f"Translate each numbered line into {name_for(language_code)}. These are short button "
        "labels in a banking app. Reply with the same numbered list, same count, same order, "
        "nothing else. Keep reference codes unchanged."
    )
    try:
        out = _chat(system, numbered)
    except Exception as exc:  # noqa: BLE001
        logger.warning("translation_chips_failed", error=str(exc)[:200])
        return items
    lines = [re.sub(r"^\s*\d+[.)]\s*", "", l).strip() for l in (out or "").split("\n") if l.strip()]
    return lines if len(lines) == len(items) else items
