"""Asking the customer how it went, and recording what they say.

Asked in the conversation at the moment it ends, because that is the only time the customer still
remembers what happened — a survey emailed three days later is answered by the angry and nobody
else, which is why most banks' satisfaction numbers are noise.

One ask, once, and never a second time if they ignore it. A bot that chases feedback is worse than
one that never asks: the customer came for help, not to fill in a form.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import CareFeedback, Customer, TenantBank
from app.models.care_feedback import SOURCE_AFTER_CHAT, SOURCE_AFTER_HANDOFF

logger = logging.getLogger(__name__)

_PENDING_KEY = "feedback_pending"

# Words people actually use, mapped to a score. Only used to make the list sortable — the sentence
# is what an agent reads, and a rating guessed from it is never presented as something the customer
# chose.
_POSITIVE = ("excellent", "perfect", "great", "amazing", "wonderful", "brilliant", "very good",
             "very helpful", "helpful", "good", "nice", "thanks", "thank you", "fast", "quick")
_NEGATIVE = ("terrible", "awful", "useless", "rubbish", "horrible", "worst", "bad", "poor",
             "slow", "unhelpful", "disappointed", "frustrating", "annoying")

# "It gets a 4" / "4/5" / a bare "5". Bounded 1-5 so a stray amount in the sentence is not read as
# a score.
_RATING_RE = re.compile(r"\b([1-5])\s*(?:/\s*5|out of 5|stars?)?\b")


def ask_pending(session: Any) -> Dict[str, Any] | None:
    state = (session.metadata_ or {}).get(_PENDING_KEY)
    return state if isinstance(state, dict) else None


def mark_asked(session: Any, *, escalation_id: str | None = None, agent: str | None = None,
               source: str = SOURCE_AFTER_CHAT) -> None:
    ctx = dict(session.metadata_ or {})
    ctx[_PENDING_KEY] = {
        "asked_at": datetime.now(timezone.utc).isoformat(),
        "escalation_id": escalation_id,
        "agent": agent,
        "source": source,
    }
    session.metadata_ = ctx


def clear_pending(session: Any) -> None:
    ctx = dict(session.metadata_ or {})
    ctx.pop(_PENDING_KEY, None)
    session.metadata_ = ctx


def already_asked(session: Any, escalation_id: str | None = None) -> bool:
    """True once *this case* has been asked about, whether or not they answered.

    Kept separate from the pending flag so that clearing the flag after an answer does not make the
    assistant eligible to ask again later in the same conversation.

    Scoped to the escalation rather than the conversation. It used to be one flag per session,
    which is right for "do not nag twice about the same thing" and wrong for everything else: a
    chat is a long-lived thing — one here ran across two days and four separate cases — so the
    first resolved case set the flag and every case after it was silently skipped. Asking once
    per case is what a person would do.

    With no escalation id it falls back to the old session-wide flag, which is what the
    end-of-chat prompt wants: that one really should happen at most once.
    """
    meta = session.metadata_ or {}
    if escalation_id:
        return str(escalation_id) in set(meta.get("feedback_asked_escalations") or [])
    return bool(meta.get("feedback_asked_at"))


def note_asked(session: Any, escalation_id: str | None = None) -> None:
    ctx = dict(session.metadata_ or {})
    ctx["feedback_asked_at"] = datetime.now(timezone.utc).isoformat()
    if escalation_id:
        seen = list(ctx.get("feedback_asked_escalations") or [])
        if str(escalation_id) not in seen:
            seen.append(str(escalation_id))
        # Bounded: a conversation cannot accumulate an unbounded list, and a case from fifty
        # escalations ago is not one anybody is still going to be asked about.
        ctx["feedback_asked_escalations"] = seen[-50:]
    session.metadata_ = ctx


def infer_rating(text: str) -> int | None:
    """A number if they gave one, else a guess from the words, else nothing."""
    t = (text or "").lower().strip()
    if not t:
        return None
    m = _RATING_RE.search(t)
    if m:
        return int(m.group(1))
    if any(w in t for w in _NEGATIVE):
        return 2
    if any(w in t for w in _POSITIVE):
        return 5
    return None


# Replies that are a polite brush-off rather than an opinion. Storing "no thanks" as feedback would
# fill the list with non-answers and drag any average around for no reason.
_DECLINES = ("no", "nope", "no thanks", "no thank you", "not now", "later", "skip", "nah",
             "maybe later", "cancel")


#: Things a person asks for. A message containing one of these is a new request, whatever else
#: is in it — nobody rates a conversation by saying "find me the nearest atm".
_IS_A_REQUEST = (
    "find", "show", "where", "how do", "how can", "can you", "can i", "i want", "i need",
    "help me", "check", "send", "give me", "list", "block", "unblock", "book", "transfer",
    "balance", "statement", "transaction", "atm", "branch", "card", "loan", "borrow",
    "payment", "dispute", "fraud", "agent", "?",
)


def looks_like_feedback(text: str) -> bool:
    """Is this an answer to "how did we do?", or a new request that happened to come next?

    Capturing anything was the bug. The prompt sits open until the customer says something, and
    "find me the nearest atm" was filed as a comment and answered "thank you, that's been
    passed to the team" — the assistant thanking somebody for a question it never answered.
    That is worse than not asking for feedback at all: the customer's actual request vanished
    into a feedback table.

    So the message has to look like an answer: a score, a verdict, or something short enough to
    be one. Anything that reads as a request is treated as a change of subject, and the caller
    lets it route normally.
    """
    t = " ".join(str(text or "").lower().replace("'", "").split()).strip(" .!")
    if not t:
        return False
    if any(w in t for w in _IS_A_REQUEST):
        return False
    if _RATING_RE.search(t):
        return True
    if any(w in t for w in _POSITIVE + _NEGATIVE):
        return True
    # A short remark with no request in it — "it was fine", "could be better", "ok I guess".
    return len(t.split()) <= 6


def is_decline(text: str) -> bool:
    t = " ".join((text or "").lower().replace("'", "").split()).strip(" .!")
    return t in _DECLINES


async def record(
    db: AsyncSession,
    bank: TenantBank,
    *,
    customer: Customer | None,
    customer_external_id: str | None,
    session_id: str | None,
    chat_session_id: Any | None,
    comment: str,
    escalation_id: Any | None = None,
    agent: str | None = None,
    source: str = SOURCE_AFTER_CHAT,
) -> CareFeedback | None:
    """Store one piece of feedback. Never raises — losing it must not break the customer's turn."""
    try:
        row = CareFeedback(
            tenant_id=bank.id,
            customer_external_id=customer_external_id or (customer.external_id if customer else None),
            customer_id=customer.id if customer is not None else None,
            session_id=session_id,
            chat_session_id=chat_session_id,
            escalation_id=escalation_id,
            agent=agent,
            rating=infer_rating(comment),
            comment=(comment or "").strip()[:4000],
            source=source if source in (SOURCE_AFTER_CHAT, SOURCE_AFTER_HANDOFF) else SOURCE_AFTER_CHAT,
        )
        db.add(row)
        await db.flush()
        return row
    except SQLAlchemyError:
        logger.warning("care_feedback_write_failed", exc_info=True)
        return None


_COMPLAINT_KEY = "complaint_pending"


def mark_complaint_pending(
    session: Any, *, feedback_id: Any, references: list[str], comment: str | None = None
) -> None:
    """Remember that the assistant asked which case a complaint was about.

    Without this the customer answers "FNB-28HTA" into a void: the reply is a bare reference code,
    which matches no banking intent, and the complaint stays attached to nothing.

    ``comment`` is the complaint itself, carried across the question. The next message is the
    reference code, so without it the case raised on the customer's behalf would be titled
    "FNB-7K8CW" — the answer to the question, not the thing being complained about.
    """
    ctx = dict(session.metadata_ or {})
    ctx[_COMPLAINT_KEY] = {
        "feedback_id": str(feedback_id),
        "references": list(references),
        "comment": (comment or "")[:2000] or None,
    }
    session.metadata_ = ctx


def complaint_pending(session: Any) -> Dict[str, Any] | None:
    state = (session.metadata_ or {}).get(_COMPLAINT_KEY)
    return state if isinstance(state, dict) else None


def clear_complaint_pending(session: Any) -> None:
    ctx = dict(session.metadata_ or {})
    ctx.pop(_COMPLAINT_KEY, None)
    session.metadata_ = ctx


async def link_to_case(
    db: AsyncSession, feedback_id: Any, *, escalation_id: Any, agent: str | None
) -> bool:
    """Attach an already-recorded complaint to the case it was about."""
    try:
        row = await db.get(CareFeedback, feedback_id)
        if row is None:
            return False
        row.escalation_id = escalation_id
        row.agent = agent
        row.source = SOURCE_AFTER_HANDOFF
        await db.flush()
        return True
    except SQLAlchemyError:
        logger.warning("care_feedback_link_failed", exc_info=True)
        return False


def handback_text(bank: TenantBank, *, agent_name: str | None = None) -> str:
    """The assistant saying it is back. Sent every single time a case closes.

    Separate from the question below because the two have different rules. Telling somebody the
    human has finished is not optional and not repetitive — the assistant stands down for the
    duration of a handoff, so without this the customer is typing to a person who has gone. The
    feedback question is a favour being asked, and a favour asked twice is nagging. Welding them
    into one string meant the "do not nag" rule silently switched off the "say the human is
    gone" one.
    """
    who = f"{agent_name} has" if agent_name else "We have"
    return f"{who} closed your case — I'm back with you now."


FEEDBACK_QUESTION = (
    "Before you go: how did we do? A word or a score out of 5 is plenty, and it goes straight "
    "to the team."
)


def ask_text(bank: TenantBank, *, after_agent: str | None = None, agent_name: str | None = None) -> str:
    """Hand-back plus the question, phrased so a one-word answer is a complete answer.

    `agent_name` is the name a customer may see and should already have been through
    agent_identity. `after_agent` is the raw identifier and is accepted only so existing callers
    keep working — it is never printed, because it is usually an email address and splitting one
    on "@" is exactly how "franciskontoh4" ends up in a customer's chat.
    """
    return f"{handback_text(bank, agent_name=agent_name)}\n\n{FEEDBACK_QUESTION}"


def thanks_text(row: CareFeedback | None) -> str:
    """Acknowledge it without arguing with it."""
    if row is not None and row.rating is not None and row.rating <= 2:
        # A complaint deserves a route onward, not a cheerful thank-you.
        return (
            "Thank you for telling us — that's not the experience we want you to have, and I've "
            "passed it to the team with your conversation attached. If you'd like someone to look "
            "at it with you, just ask for an agent."
        )
    return "Thank you — that's been passed to the team. Anything else I can help with?"
