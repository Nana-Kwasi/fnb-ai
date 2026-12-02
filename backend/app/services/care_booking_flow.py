"""The conversation that turns "tell me about mortgages" into a booked adviser.

Four turns, and the order is the whole design:

    1. offer      "Would you like me to book you in with our mortgage adviser?"
    2. when       "When suits you?"                     <- asked BEFORE anyone is emailed
    3. how        "Online or in person?"                <- asked BEFORE anyone is emailed
    4. confirm    email the specialist, then tell the customer their name

Steps 2 and 3 come before the email because the specialist needs both to act, and because a
customer who is asked afterwards has already been told a meeting exists. Asking first also
gives them two natural chances to back out of something they only half meant.

The state lives in ``session.metadata_["pending_booking"]`` alongside the card-action
``pending_action`` it deliberately mirrors, and it clears the same competing yes/no offers —
while a booking question is open, a bare "yes" must mean exactly one thing.

What it will not do
-------------------
It never says a time is confirmed. The customer states a preference, the specialist is told,
and the customer is told the specialist will come back to them. A calendar slot nobody agreed
to is worse than no booking at all: the customer stops looking for a reply and waits.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ChatSession, TenantBank
from app.models.product_specialist import MODE_IN_PERSON, MODE_ONLINE
from app.services import advisor_booking

# A half-finished booking should not ambush someone who comes back tomorrow.
PENDING_TTL_SECONDS = 20 * 60

STEP_WHEN = "when"
STEP_HOW = "how"

#: Waiting for the customer to say which product they mean.
STAGE_ASKED_PRODUCT = "asked_product"

# A rough shape test, not validation. The address is checked properly when the officer replies
# to it; the job here is to catch "yes please" being stored as an email address.
_EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}")

_YES = {"yes", "y", "yeah", "yep", "sure", "ok", "okay", "please", "go ahead", "book", "book it",
        "yes please", "do it", "book me", "that's fine", "thats fine", "alright"}
_NO = {"no", "nope", "not now", "later", "cancel", "never mind", "nevermind", "no thanks",
       "no thank you", "stop", "don't", "dont"}

# At the email step, "no" means "no address", not "cancel the whole booking". Without this the
# global _NO check above would tear down a booking the customer had already confirmed twice.
_SKIP_EMAIL = {"skip", "no", "none", "call me", "call me instead", "no email", "dont have",
               "don't have", "rather not", "prefer not", "no thanks", "havent got", "haven't got"}

# At the confirm step these mean "use a different address", not "cancel". Kept separate from
# _SKIP_EMAIL because skipping means "don't email me at all", which is a different outcome.
_OTHER_EMAIL = {"different", "another", "change", "change it", "new one", "not that",
                "wrong", "no", "nope", "use a different address", "use a different one",
                "other", "update", "update it"}

# "Yes" to *this* question, including the chip label verbatim. Kept separate from _YES because
# the answer here is about an address, not about booking at all: a customer who taps
# "Yes, use that" is confirming a mailbox, and _YES has no reason to know that phrase.
_SAME_EMAIL = {"yes use that", "use that", "use that one", "thats right", "that is right",
               "thats correct", "that is correct", "correct", "still right", "same",
               "same one", "same address", "yes thats right", "keep it", "its fine",
               "it is fine", "thats fine"}

_ONLINE_WORDS = {"online", "virtual", "video", "zoom", "teams", "call", "phone", "remote"}
_INPERSON_WORDS = {"physical", "in person", "in-person", "branch", "office", "face to face",
                   "face-to-face", "come in", "visit"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _state(session: ChatSession) -> dict[str, Any] | None:
    p = (session.metadata_ or {}).get("pending_booking")
    if not isinstance(p, dict):
        return None
    try:
        asked = datetime.fromisoformat(str(p.get("asked_at")))
        if asked.tzinfo is None:
            asked = asked.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None
    if _now() - asked > timedelta(seconds=PENDING_TTL_SECONDS):
        return None
    return p


def has_pending_booking(session: ChatSession) -> bool:
    """True while a booking question is open, so other yes/no handlers stand down."""
    return _state(session) is not None


def _set(session: ChatSession, payload: dict[str, Any] | None) -> None:
    # `payload` is usually the very dict already sitting inside session.metadata_, mutated in
    # place by the caller. Rebuilding the outer dict is not always enough for SQLAlchemy to
    # notice a JSON column changed, and a silently-unsaved state machine looks exactly like a
    # bot that forgets the question it just asked — measured: the offer persisted, the step
    # after it did not, and the customer's answer fell through to the knowledge base.
    from sqlalchemy.orm.attributes import flag_modified

    meta = dict(session.metadata_ or {})
    if payload is None:
        meta.pop("pending_booking", None)
    else:
        meta["pending_booking"] = payload
        # Same rule the card actions follow: one open yes/no question at a time.
        meta["pdf_offer_pending"] = False
        meta.pop("pending_action", None)
    session.metadata_ = meta
    flag_modified(session, "metadata_")


def _remember_booking(session: ChatSession, reference: str) -> None:
    """Note the reference on the session so follow-up questions have something to resolve to."""
    from sqlalchemy.orm.attributes import flag_modified

    meta = dict(session.metadata_ or {})
    meta["last_booking_reference"] = reference
    session.metadata_ = meta
    flag_modified(session, "metadata_")


# ── Asking for a booking outright ───────────────────────────────────────────────────────────
#
# The flow above is reactive: it is offered at the end of a product answer, when the assistant
# already knows which product the customer is interested in. That covers the customer who was
# browsing. It does not cover the one who opens the app knowing exactly what they want and
# types "book me a meeting with an account officer" — that message matched no intent, fell to
# the knowledge-base fallback and was answered with a quoted article about account types. The
# customer asked for a person and got a leaflet.
#
# The missing step is that a direct request rarely names one product. "Account officer" is not
# a product; the bank has five things that could be meant by it. So the request opens the flow
# one stage earlier: work out which of the bank's own products it could be, and if it is more
# than one, ask — with the list — before asking anything else. Only then does it join the
# ordinary when/how/book sequence, which is unchanged.

_BOOKING_VERBS = ("book", "arrange", "schedule", "set up", "setup", "make an appointment",
                  "meet", "meeting", "appointment", "speak to", "talk to someone about",
                  "see someone", "sit down with", "consultation")
_BOOKING_TARGETS = ("officer", "adviser", "advisor", "specialist", "consultant", "manager",
                    "representative", "rep", "banker", "agent about", "someone about",
                    "appointment", "meeting")
# "Talk to an agent" is the escalation button, not a booking, and it must keep reaching the
# escalation path — a customer with a problem now is not asking for an appointment next week.
_NOT_A_BOOKING_REQUEST = ("talk to agent", "talk to an agent", "speak to an agent",
                          "human agent", "customer service", "complain")


def wants_booking(message: str) -> bool:
    """True when the customer is asking to be booked in with somebody."""
    t = " ".join(str(message or "").lower().split())
    if not t or any(x in t for x in _NOT_A_BOOKING_REQUEST):
        return False
    has_verb = any(v in t for v in _BOOKING_VERBS)
    has_target = any(x in t for x in _BOOKING_TARGETS)
    return has_verb and has_target


def _words(text: str) -> set[str]:
    return {w for w in re.split(r"[^a-z0-9]+", str(text or "").lower()) if len(w) > 2}


# Words that appear in the request itself rather than naming a product, so they must not be
# allowed to match one. Without this "book a meeting with an account officer" matches every
# product whose label contains "account".
_REQUEST_NOISE = {"book", "booking", "meeting", "meet", "appointment", "arrange", "schedule",
                  "with", "for", "the", "your", "our", "please", "want", "would", "like",
                  "officer", "adviser", "advisor", "specialist", "consultant", "manager",
                  "someone", "somebody", "person", "about", "regarding", "set", "and", "can"}


_NOT_PRODUCT_WORDS = {"day", "days", "date", "time", "change", "move", "different", "another",
                      "hey", "hi", "hello", "thanks", "thank", "you", "ok", "okay", "yes", "no",
                      "i", "a", "to", "it", "is", "my", "me", "do", "what", "how", "which"}


async def _staffed_products(db: AsyncSession, bank: TenantBank) -> list:
    """The products this bank has actually named somebody for.

    Only these are offered. Listing a product with no officer would walk the customer through
    three questions and then tell them there is nobody to send it to.
    """
    from app.services import advisor_booking, product_catalogue

    owned = await advisor_booking.bookable_products(db, bank.id)
    products = await product_catalogue.catalogue(db, bank.id)
    return [p for p in products if p.key in owned or any(i in owned for i in p.intents)]



# A day the adviser can actually put in a diary.
#
# "Next week" was accepted verbatim and passed to the adviser as the customer's preference, which
# leaves a person to guess between five days and a fortnight of ambiguity — and the customer
# believing they had said when. Anything that names a weekday, a date, or a day relative to today
# is specific enough; a bare period is not.
_VAGUE_WHEN = (
    "next week", "this week", "next month", "sometime", "some time", "any time", "anytime",
    "whenever", "soon", "later", "next few days", "coming week", "in a week", "asap",
    "as soon as possible", "early next week", "late next week", "week after",
)
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
             "mon", "tue", "tues", "wed", "thu", "thur", "thurs", "fri", "sat", "sun")
_RELATIVE_DAYS = ("today", "tomorrow", "tonight", "this afternoon", "this morning",
                  "this evening", "day after tomorrow")
_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august",
           "september", "october", "november", "december",
           "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec")


def names_a_day(text: str) -> bool:
    """True when the customer named a day an adviser could write down."""
    t = " ".join(str(text or "").lower().split())
    if not t:
        return False
    if any(d in t for d in _RELATIVE_DAYS):
        return True
    if any(d in t for d in _WEEKDAYS):
        return True
    if any(m in t for m in _MONTHS) and re.search(r"\d", t):
        return True
    # "14/9", "14-09", "on the 14th"
    if re.search(r"\b\d{1,2}\s*[/-]\s*\d{1,2}\b", t):
        return True
    if re.search(r"\b\d{1,2}(st|nd|rd|th)\b", t):
        return True
    return False


def is_vague_when(text: str) -> bool:
    """A period rather than a day — and no day named anywhere in it."""
    t = " ".join(str(text or "").lower().split())
    if not t:
        return True
    if names_a_day(t):
        return False
    return any(v in t for v in _VAGUE_WHEN) or len(t.split()) <= 2


_CHECK_INS = {"hi", "hello", "hey", "hiya", "good morning", "good afternoon", "good evening",
              "are you there", "you there", "hello are you there", "can you hear me", "anyone there"}

_TIME_WORDS = ("morning", "afternoon", "evening", "night", "noon", "midday", "lunchtime",
               "o'clock", "oclock", "weekend", "week", "month", "day", "date", "time")


_CHANGE_WHEN = re.compile(
    r"\b(reschedule|rearrange)\b"
    r"|\b(change|move|switch|different|another|other|new)\b.{0,25}\b(day|date|time|slot)\b"
)


def wants_new_time(text: str) -> bool:
    """A request to pick the time again, not an answer giving one."""
    t = " ".join(str(text or "").lower().split())
    return bool(_CHANGE_WHEN.search(t)) and not names_a_day(t)


_QUESTION_START = re.compile(
    r"^(what|whats|what's|how|why|when|where|who|which|can|could|is|are|do|does|will|would)\b"
)


def _is_question(text: str) -> bool:
    t = " ".join(str(text or "").lower().split())
    return t.endswith("?") or bool(_QUESTION_START.match(t))


# ── Real dates ───────────────────────────────────────────────────────────────────────────────
#
# Advisers work Monday to Friday, 8:30 to 4. Every day the assistant suggests is a future
# weekday, and every day a customer names is checked against today: the examples used to read
# "14 September, 2pm" in October, the "which day?" options were the next three calendar days
# (Saturday and Sunday included), and a past date or a weekend was written down as given.

_WEEKDAY_NAMES = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_MONTH_NAMES = ["january", "february", "march", "april", "may", "june", "july", "august",
                "september", "october", "november", "december"]
_OPEN_HOUR, _CLOSE_HOUR = 8.5, 16.0


def _today() -> date:
    return _now().date()  # Accra is UTC+0 all year


def _fmt_day(d: date) -> str:
    return f"{_WEEKDAY_NAMES[d.weekday()].title()} {d.day} {_MONTH_NAMES[d.month - 1].title()}"


def _next_weekdays(n: int, after: date | None = None) -> list[date]:
    d, out = after or _today(), []
    while len(out) < n:
        d += timedelta(days=1)
        if d.weekday() < 5:
            out.append(d)
    return out


def _example_line() -> str:
    a, b = _next_weekdays(2)
    return (f"for example \"{_fmt_day(a)}, morning\" or "
            f"\"{b.day} {_MONTH_NAMES[b.month - 1].title()}, 2pm\"")


def _when_chips() -> list[str]:
    a, b = _next_weekdays(2)
    return [f"{_fmt_day(a)}, morning", f"{_fmt_day(b)}, afternoon", "Next week"]


def resolve_day(text: str, today: date | None = None) -> date | None:
    """The calendar date a customer means, or None when they gave a period rather than a day."""
    today = today or _today()
    t = " ".join(re.sub(r"[^a-z0-9/ ]", " ", str(text or "").lower()).split())
    if "day after tomorrow" in t:
        return today + timedelta(days=2)
    if re.search(r"\btomorrow\b", t):
        return today + timedelta(days=1)
    if re.search(r"\btoday\b|\bthis (morning|afternoon)\b", t):
        return today
    for idx, name in enumerate(_WEEKDAY_NAMES):
        if re.search(rf"\b{name[:3]}(?:{name[3:]})?\b", t):
            ahead = (idx - today.weekday()) % 7
            # "Next Tuesday" usually means the coming one; the confirmation states the date
            # ("Tuesday 13 October"), so a customer who meant the week after can say so.
            if ahead == 0:
                ahead = 0 if _now().hour + _now().minute / 60 < _CLOSE_HOUR - 1 else 7
            return today + timedelta(days=ahead)
    month = next((i for i, m in enumerate(_MONTH_NAMES) if re.search(rf"\b{m[:3]}(?:{m[3:]})?\b", t)), None)
    day_m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\b", t)
    if month is not None and day_m:
        year = today.year
        try:
            d = date(year, month + 1, int(day_m.group(1)))
        except ValueError:
            return None
        # Well in the past means next year ("3 January" said in October); just past is a mistake.
        if (today - d).days > 60:
            d = date(year + 1, d.month, d.day)
        return d
    num = re.search(r"\b(\d{1,2})\s*/\s*(\d{1,2})\b", t)
    if num:
        try:
            d = date(today.year, int(num.group(2)), int(num.group(1)))
        except ValueError:
            return None
        return date(today.year + 1, d.month, d.day) if (today - d).days > 60 else d
    return None


def _out_of_hours(text: str) -> bool:
    t = str(text or "").lower()
    if re.search(r"\b(evening|night|tonight)\b", t):
        return True
    m = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)", t)
    if not m:
        return False
    hour = int(m.group(1)) % 12 + (12 if m.group(3).startswith("p") else 0)
    at = hour + int(m.group(2) or 0) / 60
    return not (_OPEN_HOUR <= at < _CLOSE_HOUR)


def _time_part(text: str) -> str:
    t = str(text or "").lower()
    m = re.search(r"\b(\d{1,2}(?::\d{2})?\s*(?:am|pm))\b", t)
    if m:
        return m.group(1).replace(" ", "")
    m = re.search(r"\b(morning|afternoon|midday|noon|lunchtime)\b", t)
    return m.group(1) if m else ""


def sounds_like_a_time(text: str) -> bool:
    """Could this be an answer to "when would suit you?" at all?

    Without this, every reply at that step was taken as an attempt at a time. A customer who
    left the conversation and came back with "Hey." was told "Which day works best?" — the
    greeting read as a vague answer to a question asked eight minutes earlier.
    """
    t = " ".join(str(text or "").lower().split())
    if not t:
        return False
    if names_a_day(t) or any(v in t for v in _VAGUE_WHEN):
        return True
    if re.search(r"\b\d{1,2}(:\d{2})?\s*(am|pm|a\.m\.|p\.m\.)?\b", t):
        return True
    return any(re.search(rf"\b{re.escape(w)}s?\b", t) for w in _TIME_WORDS)


def _pick(products: list, message: str) -> list:
    """Products the customer's own words point at, best first. Empty means they named none."""
    wanted = _words(message) - _REQUEST_NOISE
    if not wanted:
        return []
    scored = []
    for p in products:
        overlap = len(_words(p.label) & wanted)
        if overlap:
            scored.append((overlap, p))
    scored.sort(key=lambda x: -x[0])
    return [p for _, p in scored]


async def start_from_request(
    db: AsyncSession,
    *,
    session: ChatSession,
    bank: TenantBank,
    message: str,
    context_hint: str | None = None,
) -> tuple[str, list[str]] | None:
    """Open the flow from a direct request. Returns (reply, chips), or None to route normally.

    ``context_hint`` is what the conversation was already about — the loan the customer was just
    quoted, say. "Speak to a loan manager" names no product, so matching on the message alone
    found nothing and the customer was shown the whole catalogue: savings accounts and
    investments offered to someone three turns into a mortgage conversation. The subject already
    on the table is a better guide to what they meant than a sentence that deliberately omits it.
    """
    products = await _staffed_products(db, bank)
    if not products:
        return (
            "I'd like to book that for you, but I can't see who handles it here yet. Let me put "
            "you through to an agent who can arrange it.",
            ["Talk to an agent"],
        )

    matches = _pick(products, message)
    if not matches and context_hint:
        matches = _pick(products, context_hint)
    matches = matches or products

    if len(matches) > 1:
        # More than one thing they could mean. Ask, and show the list — a customer cannot
        # choose between options they have not been shown, and "which product?" on its own
        # invites a guess that will be wrong.
        _set(session, {
            "stage": STAGE_ASKED_PRODUCT,
            "options": [{"key": p.key, "label": p.label} for p in matches[:8]],
            "asked_at": _now().isoformat(),
        })
        lines = ["Happy to set that up. Which of these would you like to talk about?", ""]
        lines += [f"• {p.label}" for p in matches[:8]]
        lines += ["", "Tell me which one and I'll find the right person."]
        return "\n".join(lines), [p.label for p in matches[:3]]

    return await _begin_for_product(db, session=session, bank=bank, product=matches[0])


async def _begin_for_product(db, *, session, bank, product) -> tuple[str, list[str]]:
    """They have settled on a product. Name the person, then ask when — the usual sequence."""
    from app.services import advisor_booking

    specialist, label = await advisor_booking.find_specialist(db, bank.id, product.key)
    if specialist is None:
        # Nothing more to ask about, so the flow ends here rather than leaving the "which
        # product?" question open — otherwise every following message was answered with the
        # same list again, including the answers to questions this had stopped asking.
        _set(session, None)
        return (
            f"I can't see who handles {product.label.lower()} here, so I don't want to promise "
            f"you a name I'm not sure of. Let me pass you to an agent who can arrange it.",
            ["Talk to an agent"],
        )
    _set(session, {
        "stage": "asked_when",
        "product_key": product.key,
        "product_label": label or product.label,
        "specialist_name": specialist.full_name,
        "asked_at": _now().isoformat(),
    })
    title = f", {specialist.job_title}" if specialist.job_title else ""
    return (
        f"That'll be **{specialist.full_name}**{title}, who handles "
        f"{(label or product.label).lower()}.\n\n"
        f"When would suit you? Advisers are in Monday to Friday, 8:30 to 4. A day and a rough "
        f"time is enough — {_example_line()}.",
        _when_chips(),
    )


def offer(session: ChatSession, *, product_key: str, product_label: str, specialist_name: str) -> str:
    """Open the flow. Returns the line to append to whatever the assistant just said."""
    _set(session, {
        "step": STEP_WHEN,
        "stage": "offered",
        "product_key": product_key,
        "product_label": product_label,
        "specialist_name": specialist_name,
        "asked_at": _now().isoformat(),
    })
    return (
        f"\n\nWould you like me to book you in with {specialist_name}, who handles "
        f"{product_label.lower()} here? Just say yes and I'll set it up."
    )


def _depunct(text: str) -> str:
    """Lower-case words only, single-spaced — so "Yes, use that" matches "yes use that"."""
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", str(text or "").lower()).split())


def _looks_like(text: str, words: set[str]) -> bool:
    # Punctuation stripped: a spoken answer always arrives with a full stop ("Online."), and
    # "online." is not in any word list — voice customers were asked the same question twice.
    t = _depunct(text)
    return t in words or any(w in t for w in words if " " in w)


async def handle(
    db: AsyncSession,
    *,
    session: ChatSession,
    bank: TenantBank,
    message: str,
    customer_external_id: str,
    customer_name: str | None = None,
    customer_email: str | None = None,
    customer_phone: str | None = None,
) -> tuple[str, list[str]] | None:
    """Advance the flow if one is open. Returns (reply, suggested_actions) or None.

    None means "this message was not part of a booking" and the caller should route it
    normally — a customer is allowed to change the subject mid-flow, and hijacking every
    message until they answer would trap them.
    """
    state = _state(session)
    if state is None:
        return None

    text = str(message or "").strip()
    low = " ".join(text.lower().split())

    # "No" means cancel — except at the two email steps, where it means "I haven't got one" or
    # "that address is wrong". A customer who has already said yes, given a day and picked a
    # format has not changed their mind by declining an address, and tearing the booking down
    # there would be the rudest possible reading of a one-word answer.
    if _looks_like(low, _NO) and (session.metadata_ or {}).get(
        "pending_booking", {}
    ).get("stage") not in ("asked_email", "confirm_email"):
        _set(session, None)
        return (
            "No problem — I won't book anything. Ask me any time if you change your mind.",
            ["Ask something else", "Talk to an agent"],
        )

    stage = state.get("stage")
    label = state.get("product_label", "this")

    # A greeting or "are you there?" is never an answer to a booking question. Each step used
    # to read it as one — "Hi." at the format step got "Sorry — online, or in person?" — so the
    # customer could not even say hello without being pushed back into the form. The router
    # answers it; the booking stays open until it expires.
    if _depunct(low) in _CHECK_INS:
        return None

    # "Can I change the day?" — back to the when question, from any step after it. Before this
    # it was stored verbatim as the time ("Noted — Can I change the day?") or, at the when step,
    # read as a vague answer.
    if stage in ("asked_when", "asked_how", "confirm_email", "asked_email") and wants_new_time(low):
        state.update(stage="asked_when", asked_at=_now().isoformat(), when_reprompted=False)
        state.pop("when_text", None)
        _set(session, state)
        return (
            f"Of course. What day and time would suit you instead? {_example_line()[0].upper()}"
            f"{_example_line()[1:]}.",
            _when_chips(),
        )

    # ── Turn 0: which product, when the request did not name one. ──
    if stage == STAGE_ASKED_PRODUCT:
        from app.services import product_catalogue

        options = state.get("options") or []
        chosen = None
        # Time and change words are not product words: "Can I change the day?" matched
        # "32 Day Interest Plus" on "day" and booked the wrong specialist.
        wanted = _words(text) - _REQUEST_NOISE - _NOT_PRODUCT_WORDS
        best = 0
        for opt in options:
            overlap = len(_words(opt.get("label", "")) & wanted)
            if overlap > best:
                best, chosen = overlap, opt
        # A bare number is a fair answer to a list, and some customers will give one.
        if chosen is None:
            digits = re.fullmatch(r"\s*(\d{1,2})\s*", text or "")
            if digits:
                idx = int(digits.group(1)) - 1
                if 0 <= idx < len(options):
                    chosen = options[idx]
        if chosen is None and not wanted:
            # Nothing in it could name a product — a greeting, or a different question. Let
            # the router answer it rather than repeating the list at them; the choice stays
            # open until it expires.
            return None
        if chosen is None:
            state.update(asked_at=_now().isoformat())  # re-asking keeps the booking alive
            _set(session, state)
            return (
                "Sorry — which one did you mean?\n\n"
                + "\n".join(f"• {o.get('label')}" for o in options),
                [o.get("label") for o in options[:3]],
            )
        product = next(
            (p for p in await product_catalogue.catalogue(db, bank.id) if p.key == chosen.get("key")),
            None,
        )
        if product is None:
            _set(session, None)
            return None
        return await _begin_for_product(db, session=session, bank=bank, product=product)

    # ── Turn 1: they said yes to the offer. Ask when. ──
    if stage == "offered":
        if not _looks_like(low, _YES):
            # Not an answer to the question asked. Let the normal router take it.
            return None
        state.update(stage="asked_when", asked_at=_now().isoformat())
        _set(session, state)
        return (
            f"Good. When would suit you for the {label.lower()} conversation? "
            f"Advisers are in Monday to Friday, 8:30 to 4. A day and a rough time is enough — "
            f"{_example_line()}.",
            _when_chips(),
        )

    # ── Turn 2: they told us when. Ask how. ──
    if stage == "asked_when":
        if not sounds_like_a_time(text):
            # Not an answer to the question asked — a greeting, or something else entirely.
            # Let the normal router answer it; the booking stays open until it expires, so
            # "Thursday" a turn later still lands here.
            return None
        # A period is not a day. Ask once, then accept whatever comes back — pressing a second
        # time reads as an interrogation, and an adviser can work with "next week, Tuesday-ish".
        if is_vague_when(text) and not state.get("when_reprompted"):
            state.update(when_reprompted=True, asked_at=_now().isoformat())
            _set(session, state)
            _examples = [_fmt_day(d) for d in _next_weekdays(3)]
            return (
                f"Which day works best? {', '.join(_examples[:2])} or {_examples[2]} — "
                "or give me a date and I'll pass it on exactly.",
                _examples,
            )
        # A real day: check it before writing it down, and write it down as a date.
        when = text.strip().rstrip(".!")
        day = resolve_day(text)
        if day is None and state.get("day_hint"):
            # "Morning" after "what time on Tuesday 13 October?" — the day was already agreed.
            try:
                day = date.fromisoformat(state["day_hint"])
            except ValueError:
                day = None
        if day is not None:
            options = _next_weekdays(2, after=max(day, _today()) if day.weekday() >= 5 else None)
            choice = f"Would {_fmt_day(options[0])} or {_fmt_day(options[1])} suit you?"
            if day < _today():
                state.update(asked_at=_now().isoformat())
                _set(session, state)
                return (f"{_fmt_day(day)} has already passed. {choice}",
                        [_fmt_day(options[0]), _fmt_day(options[1])])
            if day.weekday() >= 5:
                state.update(asked_at=_now().isoformat())
                _set(session, state)
                return (f"Our advisers work Monday to Friday, so {_fmt_day(day)} won't work. {choice}",
                        [_fmt_day(options[0]), _fmt_day(options[1])])
            if _out_of_hours(text):
                state.update(asked_at=_now().isoformat(), day_hint=day.isoformat())
                _set(session, state)
                return (f"Advisers are available between 8:30am and 4pm. What time on "
                        f"{_fmt_day(day)} suits you in that window?",
                        ["Morning", "Afternoon"])
            part = _time_part(text)
            when = _fmt_day(day) + (f", {part}" if part else "")
        elif _out_of_hours(text):
            state.update(asked_at=_now().isoformat())
            _set(session, state)
            return ("Advisers are available Monday to Friday, between 8:30am and 4pm. What day and "
                    "time in that window suits you?", _when_chips())
        state.update(
            when_text=when[:200],
            stage="asked_how",
            asked_at=_now().isoformat(),
        )
        _set(session, state)
        return (
            f"Noted — {when}. Would you like that online, or in person at a branch?",
            ["Online", "In person"],
        )

    # ── Turn 3: they told us how. Book it, or ask how to reach them first. ──
    mode: str | None = None
    if stage == "asked_how":
        # Any of the words anywhere in the reply: "At the branch, please." is an answer.
        _tokens = set(_depunct(low).split())
        if _looks_like(low, _INPERSON_WORDS) or _tokens & _INPERSON_WORDS:
            mode = MODE_IN_PERSON
        elif _looks_like(low, _ONLINE_WORDS) or _tokens & _ONLINE_WORDS:
            mode = MODE_ONLINE
        elif len(low.split()) > 3 or _is_question(low):
            # A sentence or a question about something else ("What's my balance?"). Answer that
            # instead of repeating the question.
            return None
        else:
            # Re-asking is activity: it restarts the expiry clock. It used not to, so a customer
            # asked again at 14:10 found at 14:17 that a booking begun at 13:51 had silently
            # lapsed, and their "Online" was routed as a new conversation.
            state.update(asked_at=_now().isoformat())
            _set(session, state)
            return (
                "Sorry — online, or in person at a branch?",
                ["Online", "In person"],
            )

        # The bank has no way to reach them. Ask, rather than send the adviser a booking with
        # no contact route — that adviser has a name, a time and a product, and nothing to do
        # with any of it. Asked here because the customer is still in the conversation and can
        # answer in one line; an hour later they are gone and it becomes a phone call.
        adviser = state.get("specialist_name") or "the adviser"
        if customer_email:
            # Confirm the address we hold rather than assuming it. It may be years old, it may
            # be a work address they have left, and the customer is the only person who knows.
            # The cost of asking is one line; the cost of not asking is an adviser replying into
            # a dead mailbox while the customer waits for a call that has already been sent.
            state.update(mode=mode, stage="confirm_email", asked_at=_now().isoformat())
            _set(session, state)
            return (
                f"One more thing — {adviser} will reply to **{customer_email}**. "
                f"Is that still the best address?",
                ["Yes, use that", "Use a different address"],
            )
        if not customer_phone:
            state.update(mode=mode, stage="asked_email", asked_at=_now().isoformat())
            _set(session, state)
            return (
                f"One more thing — we don't have an email address on file for you, and "
                f"{adviser} will need somewhere to reply. "
                f"What's the best address to use?",
                ["Skip — call me instead"],
            )

    # ── Turn 3b: they confirmed, corrected, or replaced the address we already had. ──
    elif stage == "confirm_email":
        typed = _EMAIL_RE.search(text)
        if typed is not None:
            # They answered the question by giving the right address outright.
            customer_email = typed.group(0)
            mode = state.get("mode") or MODE_ONLINE
        elif _looks_like(low, _OTHER_EMAIL):
            state.update(stage="asked_email", asked_at=_now().isoformat())
            _set(session, state)
            return (
                "No problem — what address should they use?",
                ["Skip — call me instead"],
            )
        # Punctuation stripped before matching: the chip sends "Yes, use that" and a comma is
        # not a different answer.
        elif _looks_like(_depunct(low), _SAME_EMAIL) or _looks_like(_depunct(low), _YES):
            mode = state.get("mode") or MODE_ONLINE
        else:
            return (
                f"Sorry — should {state.get('specialist_name') or 'the adviser'} reply to "
                f"**{customer_email}**, or would you rather give a different address?",
                ["Yes, use that", "Use a different address"],
            )

    # ── Turn 3c: the address, when we had to ask for one. ──
    elif stage == "asked_email":
        skip = _looks_like(low, _SKIP_EMAIL)
        found = None if skip else _EMAIL_RE.search(text)
        if not skip and found is None:
            return (
                "That doesn't look like an email address — could you type it again? "
                "Or say skip and I'll ask them to call you instead.",
                ["Skip — call me instead"],
            )
        if found is not None:
            customer_email = found.group(0)
        mode = state.get("mode") or MODE_ONLINE

    else:
        return None

    # ── Both roads meet here: we have a mode, and whatever contact details we could get. ──
    if mode is None:
        return None

    _set(session, None)  # the flow is over whatever happens next
    booking, specialist, outcome = await advisor_booking.create_booking(
        db,
        bank=bank,
        customer_external_id=customer_external_id,
        product_key=state.get("product_key", ""),
        product_label=label,
        preferred_at_text=state.get("when_text"),
        meeting_mode=mode,
        customer_name=customer_name,
        customer_email=customer_email,
        customer_phone=customer_phone,
        session_id=getattr(session, "session_id", None) or None,
        customer_note=f"Asked about {label.lower()} in the app assistant.",
    )

    # Remember that this conversation has a booking behind it, before branching on the
    # outcome. It is what lets the very next message — "check if the email is sent" — be
    # understood as being about the booking rather than about a payment, without the
    # customer having to say the word. Set on failure too: that customer is handed a
    # reference and is the most likely of anyone to ask whether it got through.
    if booking is not None:
        _remember_booking(session, booking.reference_code)

    if outcome == "no_owner":
        # Never invent an adviser. Hand to a human instead.
        return (
            f"I can't see who handles {label.lower()} here, so I don't want to promise you "
            f"a name I'm not sure of. Let me pass you to an agent who can arrange it.",
            ["Talk to an agent"],
        )

    if outcome == "failed":
        detail = (booking.delivery_detail or "") if booking else ""
        return (
            f"I couldn't get the message through to {specialist.full_name} just now, so I "
            f"won't tell you it's booked when it isn't. Your reference is "
            f"{booking.reference_code if booking else '—'} — shall I put you through to an "
            f"agent who can arrange it directly?",
            ["Talk to an agent", "Try again"],
        )

    when = state.get("when_text") or "the time you mentioned"
    how = "online" if mode == MODE_ONLINE else "in person"
    where = ""
    if mode == MODE_IN_PERSON and specialist.office_location:
        where = f" at {specialist.office_location}"
    title = f", {specialist.job_title}" if specialist.job_title else ""
    return (
        f"Done. I've sent your details to **{specialist.full_name}**{title}, who handles "
        f"{label.lower()}.\n\n"
        f"They have your preference for **{when}**, {how}{where}, and they'll contact you "
        f"to confirm the exact time. Your reference is **{booking.reference_code}**.\n\n"
        f"Nothing is locked in until they come back to you — if you don't hear anything, "
        f"quote that reference and we'll chase it.",
        ["Ask something else", "Talk to an agent"],
    )
