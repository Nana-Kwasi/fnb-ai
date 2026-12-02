"""Find the words real customers use that the intent sheets do not contain.

Every phrase in the router's index was written by someone imagining how a customer might
phrase a request. That is a reasonable start and a poor finish: the vocabulary work done on
2026-08-23 lifted held-out paraphrase recall from 14% to 79%, and every phrase in it was still
a guess. Meanwhile the product has real customers typing real sentences, and the ones it
*failed* on are recorded.

This reads the messages the router refused (or answered only with a generic fallback) and
groups them, so the next round of vocabulary comes from the customers rather than from us.

It deliberately stops short of editing the intent sheets. A phrase list is a product decision
— it changes what the bank promises to answer — and a script that silently appends whatever
customers typed would eventually teach the router to answer things the bank cannot do.

Usage
    python scripts/mine_care_phrases.py                 # report
    python scripts/mine_care_phrases.py --limit 2000
    python scripts/mine_care_phrases.py --csv out.csv   # worksheet for triage
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import csv
import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
os.chdir(BACKEND)

from sqlalchemy import select  # noqa: E402

from app.database import AsyncAdminSessionLocal as Session  # noqa: E402
from app.models import ChatMessage  # noqa: E402
from app.ml.care_rules_loader import load_intent_rules  # noqa: E402
from app.services import care_routing as cr  # noqa: E402

# Intents that mean "the router did not commit". A turn answered by one of these is a turn the
# vocabulary failed on, whatever the customer thought of the reply.
UNRESOLVED = {"GENERAL_SUPPORT", "OUT_OF_SCOPE", "KB_ANSWER", "", None}

# Turns the router is RIGHT to refuse, filtered out so they stop dominating the report.
#
# On the first run, 62 of 132 "gaps" were "Hi" / "hello" / "thanks, that's all" and one was
# "what do you think about the weather today". None is a vocabulary gap: greetings and
# closings belong to care_greeting, and the weather question is a correct refusal. Leaving
# them in buries the seven real finds under noise, and worse, invites someone to "fix" them
# by teaching the router to answer small talk.
import re as _re

NOT_A_GAP = tuple(
    _re.compile(p, _re.I)
    for p in (
        r"^\s*(hi|hey|hello|yo|good (morning|afternoon|evening)|how are you|how far)\b",
        r"^\s*(thanks|thank you|thx|ok|okay|cool|great|nice|bye|goodbye|cheers)\b",
        r"^\s*(yes|no|yep|nope|sure|maybe|today|this month|last month)\s*[.!]?\s*$",
        r"\bweather\b|\bjoke\b|\bfootball\b|\bpoem\b",
    )
)


def is_small_talk(msg: str) -> bool:
    return any(r.search(msg or "") for r in NOT_A_GAP)


async def load_turns(limit: int) -> list[tuple[str, str | None]]:
    """(customer message, the intent the assistant replied with) pairs, newest first."""
    async with Session() as db:
        rows = (
            await db.execute(
                select(ChatMessage.session_id, ChatMessage.role, ChatMessage.content,
                       ChatMessage.intent, ChatMessage.created_at)
                .order_by(ChatMessage.created_at.desc())
                .limit(limit * 3)
            )
        ).all()
    # Pair each customer turn with the assistant turn that followed it in the same session.
    by_session: dict = collections.defaultdict(list)
    for sid, role, content, intent, created in rows:
        by_session[sid].append((created, role, content, intent))
    out: list[tuple[str, str | None]] = []
    for sid, turns in by_session.items():
        turns.sort(key=lambda t: t[0])
        for i, (_, role, content, _intent) in enumerate(turns):
            if role != "user" or not (content or "").strip():
                continue
            reply_intent = next(
                (t[3] for t in turns[i + 1:] if t[1] == "assistant"), None
            )
            out.append((content.strip(), reply_intent))
    return out[:limit]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=2000)
    ap.add_argument("--csv")
    args = ap.parse_args()

    intents, _ = load_intent_rules()
    index = cr.build_index(intents)
    # Stage two is part of routing now, so mining must see what it recovers — otherwise this
    # reports gaps that were closed weeks ago.
    from app.ml.intent_search import warm_index

    semantic = warm_index()

    turns = asyncio.run(load_turns(args.limit))
    print(f"{len(turns)} customer turns; semantic stage {'ON' if semantic else 'OFF'}\n")

    refused: list[tuple[str, str]] = []
    small_talk = 0
    outcomes: collections.Counter = collections.Counter()
    for msg, reply_intent in turns:
        d = cr.route(msg, index)
        outcomes[d.outcome] += 1
        if d.outcome != cr.ANSWER and (reply_intent in UNRESOLVED) and not is_small_talk(msg):
            refused.append((msg, d.reason))
        elif d.outcome != cr.ANSWER and is_small_talk(msg):
            small_talk += 1

    total = max(1, len(turns))
    for outcome, n in outcomes.most_common():
        print(f"  router {outcome:10} {n:5}  ({100*n/total:.1f}%)")
    print(f"\n{small_talk} refusals were small talk (correctly refused; care_greeting owns those).")
    print(f"{len(refused)} turns the router refused AND the assistant could not resolve.")
    print("These are the vocabulary gaps, in the customers' own words:\n")

    # Group by the distinctive words they contain, so near-duplicates collapse.
    groups: dict = collections.defaultdict(list)
    for msg, reason in refused:
        key = " ".join(sorted(cr.content_tokens(msg))[:4]) or "(no distinctive tokens)"
        groups[key].append(msg)
    ranked = sorted(groups.items(), key=lambda kv: -len(kv[1]))

    for key, msgs in ranked[:25]:
        print(f"  [{len(msgs):>2}x] {key}")
        for m in msgs[:2]:
            print(f"          {m[:88]}")

    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["count", "tokens", "example_message", "assign_to_intent", "add_as_phrase"])
            for key, msgs in ranked:
                w.writerow([len(msgs), key, msgs[0], "", ""])
        print(f"\nworksheet: {args.csv}")
        print("Fill assign_to_intent / add_as_phrase, then add them to care_intent_rules.json")
        print("and RE-RUN scripts/calibrate_care_routing.py --sweep: new phrases move every IDF.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
