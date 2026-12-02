"""Finding a branch or an ATM, and saying what you can do there.

"Find an ATM near me that supports cash deposits" is two questions, and a map answers only the
first. What separates a useful answer from a shrug is the second half — which of the nearby
machines actually takes a deposit at eleven at night — and that is bank data, not map data.

Location is handled in the order a customer can actually supply it:

  1. coordinates, when the app has permission and sent them — genuine nearest-first
  2. a place they typed ("near Osu", "in Kumasi") — matched against city and address
  3. neither — the bank's list, filtered by what they asked for, newest first

The third case is not a failure. Somebody who asks "which of your branches opens on Saturday"
never mentioned a location and does not want one guessed at.

Distances use the haversine formula on plain numeric columns rather than PostGIS. The query is
"nearest few to a point" over a few hundred rows per bank; adding a spatial extension to every
tenant database to avoid ten lines of arithmetic buys nothing and costs a dependency.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.location import KIND_ATM, KIND_BRANCH, BankArea, BankLocation

EARTH_RADIUS_KM = 6371.0
MAX_RESULTS = 4

#: Beyond this, the coordinates are wrong rather than the customer being far away.
#:
#: Nobody standing 12,000 km from every branch is asking for the nearest ATM to walk to — that
#: is a simulator defaulting to Cupertino, a VPN, or a stale fix. The assistant reported
#: "Kumasi Adum ATM — 12,152.2 km away" with a straight face, which is the kind of answer that
#: makes a customer stop trusting everything else it says. A bank operating across a large
#: country still fits well inside this; a reading outside it is a broken input, not a long
#: journey.
IMPLAUSIBLE_DISTANCE_KM = 800

# How far a result can be and still belong in an answer to "which is closest to me".
#
# Sorting by distance is not the same as filtering by it. A customer in Osu was shown the three
# Accra sites — correct — and then Kumasi, 250km away, in the same list and the same format. It
# reads as a fourth option rather than as the nothing-else-nearby it actually is.
#
# Two limits, and a result must clear either one:
#   * within NEARBY_RADIUS_KM outright, or
#   * within NEARBY_RELATIVE of the closest — so somewhere genuinely rural, where the nearest
#     branch is 60km away, still gets alternatives instead of a single result.
# The nearest is always kept whatever its distance: "the closest is far" is a real answer, and
# a filter that returns nothing would be a worse one.
NEARBY_RADIUS_KM = 40.0
NEARBY_RELATIVE = 3.0

#: Service words a customer uses, mapped to the tags a bank stores. The bank writes
#: "cash_deposit"; the customer says "deposit cash", "pay in money", "cash in".
_SERVICE_SYNONYMS = {
    "cash_deposit": ("deposit", "deposits", "pay in", "paying in", "cash in", "cash deposit"),
    "cash_withdrawal": ("withdraw", "withdrawal", "take out cash", "get cash"),
    "forex": ("forex", "foreign exchange", "change money", "currency", "dollars", "euros"),
    "account_opening": ("open an account", "opening an account", "new account"),
    "cheque_deposit": ("cheque", "check deposit", "pay in a cheque"),
    "card_collection": ("collect my card", "card collection", "pick up my card"),
}

_ATM_WORDS = ("atm", "cash machine", "cashpoint", "cash point")
_BRANCH_WORDS = ("branch", "office", "banking hall")


def wants_location(message: str) -> bool:
    t = " ".join(str(message or "").lower().split())
    if not t:
        return False
    return any(w in t for w in _ATM_WORDS + _BRANCH_WORDS)


def wanted_kind(message: str) -> str | None:
    """"atm", "branch", or None for either."""
    t = " ".join(str(message or "").lower().split())
    atm = any(w in t for w in _ATM_WORDS)
    branch = any(w in t for w in _BRANCH_WORDS)
    if atm and not branch:
        return KIND_ATM
    if branch and not atm:
        return KIND_BRANCH
    return None


def wanted_services(message: str) -> list[str]:
    t = " ".join(str(message or "").lower().split())
    return [tag for tag, words in _SERVICE_SYNONYMS.items() if any(w in t for w in words)]


_NEAREST_WORDS = ("nearest", "closest", "near me", "close to me", "near by", "nearby",
                  "around me", "where i am", "closest to me", "my area")

#: Shapes, not literals. A word list only ever grew by the one phrasing someone had just
#: complained about ("closet"), so the next phrasing broke it again. These cover the family:
#:   - comparatives ("which ATM is closer") — always about distance, never about hours;
#:   - "close/closed/closer/near ... to/by me|my|here" — "closed to me" is how "close to me" is
#:     typed, and is unambiguous with a person after it, unlike a bare "is the ATM closed?";
#:   - the customer offering their location ("check my location", "my current location").
_NEAREST_PATTERNS = (
    re.compile(r"\b(closer|nearer|closet)\b"),
    re.compile(r"\b(close|closed|closer|closest|near|nearer|nearest)\s+(to|by)\s+(me|my|here|where)\b"),
    re.compile(r"\bclose\s?by\b"),
    re.compile(r"\bnear\s+(my|here)\b"),
    re.compile(r"\b(my|current)\s+(current\s+)?location\b"),
    re.compile(r"\baround\s+here\b"),
)


#: What the app sends back when the customer taps Deny. Matched exactly rather than by keyword,
#: because it is generated by our own client, not typed by a person.
DECLINE_TOKEN = "__location_declined__"

_DECLINE_WORDS = ("type the area", "ill type", "i'll type", "rather not", "no thanks",
                  "dont use my location", "don't use my location", "not now", "deny")


def reads_as_decline(message: str) -> bool:
    """True when the customer has turned the location request down.

    Accepts the client's token and the words a person types, because the buttons are a
    convenience and somebody will always answer them in prose instead.
    """
    t = " ".join(str(message or "").lower().split())
    if t == DECLINE_TOKEN or any(w in t for w in _DECLINE_WORDS):
        return True
    # A bare refusal, as said aloud — the transcript always ends in a full stop ("No.").
    return " ".join(re.sub(r"[^a-z' ]", " ", t).split()) in {
        "no", "nope", "nah", "deny", "dont", "don't", "no please", "no don't", "rather not"}


def decline_reply(examples: list[str] | None = None) -> str:
    """Ask for the area, offering the bank's own neighbourhoods as examples.

    The examples were hardcoded to Osu and Kumasi, which is a guess that happens to fit one
    tenant. Drawing them from the area list means every bank suggests places its own customers
    would say, and a customer who types one of them gets a real distance back.
    """
    sample = [e for e in (examples or []) if e][:3]
    hint = (
        ", ".join(f"**{e}**" for e in sample[:-1]) + f" or **{sample[-1]}**"
        if len(sample) > 1
        else (f"**{sample[0]}**" if sample else "the town or the part of the city")
    )
    return (
        f"No problem — I won't use your location. Tell me the area you're in and I'll find the "
        f"closest one there, for example {hint}."
    )


#: Single-word triggers, matched with one edit of slack. Only these — the multi-word phrases
#: in _NEAREST_WORDS stay exact, because fuzzy matching a phrase matches almost anything.
_NEAREST_FUZZY = ("nearest", "closest", "nearby")

#: Words that sit one edit from a trigger and mean something else entirely. Every one of these
#: is taken from real traffic: "what time do you close", "I want to close my account",
#: "what time does the branch closes". Matching those as "where is the nearest ATM" would
#: answer a question nobody asked, so the exclusion list is load-bearing, not defensive.
_NEAREST_FUZZY_EXCLUDE = frozenset(
    ("close", "closes", "closed", "closing", "closure", "nears", "near")
)


def _within_one_edit(a: str, b: str) -> bool:
    """True when *a* becomes *b* with at most one insert, delete or substitution."""
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if a == b:
        return True
    if la == lb:
        return sum(1 for x, y in zip(a, b) if x != y) == 1
    if la > lb:
        a, b, la, lb = b, a, lb, la
    i = j = 0
    skipped = False
    while i < la and j < lb:
        if a[i] != b[j]:
            if skipped:
                return False
            skipped = True
            j += 1
        else:
            i += 1
            j += 1
    return True


def asks_for_nearest(message: str) -> bool:
    """True when the answer depends on where the customer is standing.

    "Which branches do forex" does not — it is a question about the bank, and asking someone
    for their location to answer it is a permission prompt with nothing behind it.

    Matched with one edit of slack on the single-word triggers. An exact word list looks
    complete and is not: **closet** is how "closest" actually gets typed, and it turned "which
    ATM is closest to me" into a dump of every ATM the bank has — the customer asked where to
    walk and got a directory. That is not a ranking bug, and no amount of work on the distance
    code would have touched it, because the nearest path was never entered.
    """
    t = " ".join(str(message or "").lower().split())
    if any(w in t for w in _NEAREST_WORDS):
        return True
    if any(p.search(t) for p in _NEAREST_PATTERNS):
        return True
    for token in re.findall(r"[a-z]+", t):
        if len(token) < 5 or token in _NEAREST_FUZZY_EXCLUDE:
            continue
        if any(_within_one_edit(token, w) for w in _NEAREST_FUZZY):
            return True
    return False


async def has_coordinates(db: AsyncSession, tenant_id: uuid.UUID) -> bool:
    """Whether this bank has geocoded anything.

    Asked before requesting permission. A bank whose location list is addresses only cannot
    answer "nearest" however precisely we know where the customer is, and prompting for
    location we then cannot use is the worst version of a permission request.
    """
    from sqlalchemy import func

    n = (
        await db.execute(
            select(func.count(BankLocation.id)).where(
                BankLocation.tenant_id == tenant_id,
                BankLocation.is_active.is_(True),
                BankLocation.latitude.isnot(None),
                BankLocation.longitude.isnot(None),
            )
        )
    ).scalar() or 0
    return n > 0


def wants_open_now(message: str) -> bool:
    t = " ".join(str(message or "").lower().split())
    return any(w in t for w in ("open now", "open right now", "24 hour", "24-hour", "24h",
                                "open late", "still open", "open at night"))


def extract_place(message: str) -> str | None:
    """A place name the customer typed, or None.

    Only after a preposition. Without that anchor, "find an ATM in Accra that takes deposits"
    and "find an ATM that takes deposits" both yield a place, one of them nonsense.
    """
    m = re.search(
        r"\b(?:near|around|close to|in|at|by)\s+((?:me|[A-Za-z][A-Za-z'\-]{2,}(?:\s+[A-Za-z][A-Za-z'\-]{2,}){0,2}))",
        str(message or ""),
        re.I,
    )
    if not m:
        return None
    place = m.group(1).strip()
    if place.lower() in ("me", "my area", "here"):
        return None
    # Words that follow the preposition but name a thing, not a place.
    if place.lower().split()[0] in ("the", "a", "an", "cash", "atm", "branch", "night", "town"):
        return None
    # The capture runs up to three words, which is right for "Achimota Mall" and wrong for
    # "Kumasi that does" — the place ends where the sentence turns back into a question. Cut at
    # the first word that continues the sentence rather than naming somewhere.
    stop = {"that", "which", "who", "open", "opens", "with", "and", "or", "for", "near",
            "close", "doing", "does", "do", "supports", "support", "takes", "take", "having",
            "has", "have", "offering", "offers", "right", "now", "today", "tonight", "please"}
    words = []
    for w in place.split():
        if w.lower() in stop:
            break
        words.append(w)
    return " ".join(words) or None


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


async def search(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    kind: str | None = None,
    services: list[str] | None = None,
    place: str | None = None,
    lat: float | None = None,
    lon: float | None = None,
    open_now: bool = False,
    #: Filled with every place that was measured, nearest first, before far ones are trimmed.
    #: It is the customer-facing working-out: "I measured all six, this one is closest".
    checked: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Matching locations, nearest first when coordinates are available."""
    stmt = select(BankLocation).where(
        BankLocation.tenant_id == tenant_id, BankLocation.is_active.is_(True)
    )
    if kind:
        stmt = stmt.where(BankLocation.kind == kind)
    rows = list((await db.execute(stmt)).scalars().all())

    if services:
        # Every requested service must be present. A customer asking for deposits and forex
        # wants one place that does both, not two places that do one each.
        rows = [
            r for r in rows
            if r.services and all(s in [str(x) for x in r.services] for s in services)
        ]
    if open_now:
        rows = [r for r in rows if r.is_24h]
    if place:
        p = place.lower()
        rows = [
            r for r in rows
            if p in (r.city or "").lower()
            or p in (r.region or "").lower()
            or p in (r.address or "").lower()
            or p in (r.name or "").lower()
        ]

    out: list[dict[str, Any]] = []
    for r in rows:
        distance = None
        if lat is not None and lon is not None and r.latitude is not None and r.longitude is not None:
            distance = _haversine_km(lat, lon, float(r.latitude), float(r.longitude))
        out.append({"row": r, "distance_km": distance})

    if any(o["distance_km"] is not None for o in out):
        # Anything without coordinates sorts last rather than being dropped: a branch a bank
        # has not geocoded is still a real branch.
        out.sort(key=lambda o: (o["distance_km"] is None, o["distance_km"] or 0))
        if checked is not None:
            checked.extend(o for o in out if o["distance_km"] is not None)
        out = _drop_far_outliers(out)
    else:
        out.sort(key=lambda o: (o["row"].kind, o["row"].name))
    return out[:MAX_RESULTS]


def _drop_far_outliers(sorted_results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep what is genuinely nearby, plus the nearest whatever happens.

    Only applied when we have real coordinates — a search by place name has no distances and
    nothing to compare.
    """
    measured = [r for r in sorted_results if r["distance_km"] is not None]
    if not measured:
        return sorted_results
    nearest = measured[0]["distance_km"]
    limit = max(NEARBY_RADIUS_KM, nearest * NEARBY_RELATIVE)
    kept = [
        r for r in sorted_results
        if r["distance_km"] is None or r["distance_km"] <= limit
    ]
    # Never return nothing: if every measured result is beyond the limit, the closest is still
    # the answer to "which is closest".
    return kept or [measured[0]]


def looks_implausible(results: list[dict[str, Any]]) -> bool:
    """True when even the closest result is too far to be a real fix on the customer."""
    measured = [r["distance_km"] for r in results if r["distance_km"] is not None]
    return bool(measured) and min(measured) > IMPLAUSIBLE_DISTANCE_KM


def implausible_reply(nearest_km: float) -> str:
    return (
        f"Something's off with the location I've been given — it puts you about "
        f"{nearest_km:,.0f} km from our nearest branch, which can't be right.\n\n"
        f"Tell me the area you're actually in and I'll find the closest one there — "
        f"**Osu**, **Kumasi**, wherever you are."
    )


def describe(results: list[dict[str, Any]], *, kind: str | None, services: list[str],
             place: str | None, open_now: bool, available: str | None = None,
             fallback: list[dict[str, Any]] | None = None,
             cities: list[str] | None = None) -> str:
    """The reply. Says what was searched for, so an empty result is intelligible.

    `available` is the list of places this bank actually covers, used only when nothing matched.
    """
    what = {KIND_ATM: "ATM", KIND_BRANCH: "branch"}.get(kind or "", "branch or ATM")
    # "branchs" is what naive pluralisation produces, and it appears in the first line of the
    # reply where it is impossible to miss.
    what_plural = {KIND_ATM: "ATMs", KIND_BRANCH: "branches"}.get(kind or "", "branches and ATMs")
    service_words = ", ".join(s.replace("_", " ") for s in services)

    if not results:
        article = "an" if what[0].upper() in "AEIOU" else "a"
        bits = [f"I don't have {article} {what}"]
        if services:
            bits.append(f"with {service_words}")
        if place:
            bits.append(f"in {place} itself")
        if open_now:
            bits.append("open right now")
        head = " ".join(bits) + "."

        # Show what there *is*, rather than naming cities and asking again.
        #
        # The place match is literal — a search for "Pokuase" compares that word against the
        # city, region, address and name on each row, and Pokuase appears in none of them even
        # though it is very much in Accra. The old reply then read as the bank claiming Pokuase
        # and Kaneshie were not in Accra, and offered nothing but the same question again; the
        # customer answered it three times and got the identical sentence back each time.
        #
        # Knowing that Pokuase sits inside Greater Accra needs either a geocoder or the bank's
        # own list of neighbourhoods. Neither is needed to be useful: put the actual branches
        # in front of them and let them choose.
        # An area we do not recognise. Ask which city rather than listing every branch.
        #
        # Dumping the lot puts Kumasi in front of somebody who just said Kasoa, which reads as
        # the assistant not having listened. It cannot know where Kasoa is — that is what the
        # area list is for, and this one is not on it — but it can ask the one question that
        # narrows it, instead of making the customer scroll past another region.
        if cities and len(cities) > 1:
            options = ", ".join(f"**{c}**" for c in cities[:-1]) + f" or **{cities[-1]}**"
            return (
                f"{head}\n\nI don't have {place} on my list of areas, so I can't work out "
                f"which of ours is closest. Which are you nearer — {options}?"
            )
        if fallback:
            lines = [head, "", "Here's what we do have — the closest of these is probably your best bet:", ""]
            lines += _render(fallback)
            return "\n".join(lines).rstrip()

        return head + (
            f"\n\nWe do have branches and ATMs in {available}. Tell me which is closest to "
            f"you and I'll give you the details."
            if available
            else "\n\nAn agent can check whether there's one near you that I can't see."
        )

    # Only call them "nearest" when something was actually measured. Without coordinates the
    # list is sorted by name, and presenting that as nearest is a wrong answer wearing the
    # clothes of a right one — the customer walks to whichever we printed first.
    measured = any(item.get("distance_km") is not None for item in results)
    noun = what if len(results) == 1 else what_plural
    if measured:
        header = f"Here {'is' if len(results) == 1 else 'are'} the nearest {noun}"
    else:
        header = f"Here {'is' if len(results) == 1 else 'are'} our {noun}"
    if services:
        header += f" with {service_words}"
    if place:
        header += f" around {place}"
    lines = [header + ":", ""]

    lines += _render(results)
    return "\n".join(lines).rstrip()


#: Rough speeds for turning kilometres into something a person can picture. City driving, not
#: motorway: Accra traffic makes 25 km/h honest. Straight-line distance understates the road, so
#: these are labelled "about" and never presented as a route.
_WALK_KMH = 5.0
_DRIVE_KMH = 25.0
_WORKING_MAX_ROWS = 5


def _duration(km: float, kmh: float) -> str:
    minutes = max(1, round(km / kmh * 60))
    if minutes < 90:
        return f"{minutes} min"
    hours = minutes / 60
    return f"{hours:.1f} hours".replace(".0 hours", " hours")


def distance_working(checked: list[dict[str, Any]], *, lat: float, lon: float,
                     kind: str | None, origin: str | None = None,
                     area: str | None = None) -> str:
    """The working-out, in plain numbers, so the customer can see the distance was measured.

    Not a formula — the customer's position, the distance to each place that was checked, which
    one won, and what that distance means on foot or by car.
    """
    if not checked:
        return ""
    noun = {KIND_ATM: "ATM", KIND_BRANCH: "branch"}.get(kind or "", "location")
    plural = {KIND_ATM: "ATMs", KIND_BRANCH: "branches"}.get(kind or "", "locations")
    where = origin or f"{abs(lat):.4f}° {'N' if lat >= 0 else 'S'}, {abs(lon):.4f}° {'E' if lon >= 0 else 'W'}"
    # Same cut-off as the answer itself (_drop_far_outliers). A Kumasi ATM 180 km away is not a
    # candidate for someone in Accra, and listing it beside the Accra ones reads as though it
    # was. It is still mentioned, in one line, so the customer knows it was considered.
    best = checked[0]["distance_km"]
    limit = max(NEARBY_RADIUS_KM, best * NEARBY_RELATIVE)
    near = [c for c in checked if c["distance_km"] <= limit]
    far = [c for c in checked if c["distance_km"] > limit]
    lines = [
        f"Let me work out which {noun} is closest to you.",
        "",
        # The area, in words, when it is known — what a person would say. Coordinates only
        # when there is nothing better.
        f"📍 You're around {area}." if area else f"📍 Your position: {where}",
        f"I measured the straight-line distance from you to the "
        f"{plural if len(near) != 1 else noun} near you:",
    ]
    for i, item in enumerate(near[:_WORKING_MAX_ROWS], start=1):
        d = item["distance_km"]
        mark = "  ← closest" if i == 1 else ""
        lines.append(f"  {i}. {item['row'].name} — {d:,.1f} km{mark}")
    if len(near) > _WORKING_MAX_ROWS:
        lines.append(f"  …and {len(near) - _WORKING_MAX_ROWS} more, all further away")
    if far:
        cities = sorted({(c["row"].city or "").strip() for c in far if (c["row"].city or "").strip()})
        where_far = f" in {', '.join(cities)}" if cities else ""
        lines.append(
            f"I left out {len(far)} {plural if len(far) != 1 else noun}{where_far} — "
            f"{far[0]['distance_km']:,.0f} km or more away, too far to be useful."
        )
    lines.append("")
    if len(near) > 1:
        # From the rounded figures on screen, so the customer's own subtraction agrees.
        gap = round(near[1]["distance_km"], 1) - round(best, 1)
        lines.append(f"{near[0]['row'].name} wins — {gap:,.1f} km nearer than the next one.")
    lines.append(
        f"🚶 {best:,.1f} km is about {_duration(best, _WALK_KMH)} on foot, or "
        f"{_duration(best, _DRIVE_KMH)} by car (roads run a little longer than a straight line)."
    )
    return "\n".join(lines)


def measured_reply(checked: list[dict[str, Any]], results: list[dict[str, Any]], *, lat: float,
                   lon: float, kind: str | None, origin: str | None = None,
                   area: str | None = None) -> str:
    """Working first, then the answer: the closest place in full.

    The working already lists every distance, so repeating the others as full cards would only
    push the answer off the screen.
    """
    working = distance_working(checked, lat=lat, lon=lon, kind=kind, origin=origin, area=area)
    if not working or not results:
        return ""
    noun = {KIND_ATM: "ATM", KIND_BRANCH: "branch"}.get(kind or "", "location")
    card = _render(results[:1])
    if card:
        card[0] = card[0].replace(f"**{results[0]['row'].name}**",
                                  f"**Your nearest {noun}: {results[0]['row'].name}**", 1)
    return working + "\n\n" + "\n".join(card).rstrip()


def _render(results: list[dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    for item in results:
        r = item["row"]
        d = item["distance_km"]
        head = f"**{r.name}**"
        if d is not None:
            head += f" — {d:.1f} km away" if d >= 0.1 else " — right here"
        lines.append(head)
        if r.address:
            lines.append(f"  {r.address}")
        detail = []
        if r.is_24h:
            detail.append("open 24 hours")
        elif r.opening_hours:
            detail.append(r.opening_hours)
        if r.services:
            detail.append(", ".join(str(s).replace("_", " ") for s in r.services))
        if detail:
            lines.append(f"  {' · '.join(detail)}")
        if r.phone:
            lines.append(f"  {r.phone}")
        lines.append("")
    return lines

# ── Following up on an answer we just gave ──────────────────────────────────────────────────

_TOO_FAR = ("far from me", "too far", "is far", "thats far", "that's far", "so far",
            "not close", "closer", "nearer", "nearby one", "something close",
            "any closer", "anything closer", "far away", "quite far", "very far")
_ANOTHER = ("what about", "how about", "any other", "another one", "others", "anywhere else",
            "somewhere else", "different one")


_NOT_A_PLACE = {
    "hi", "hello", "hey", "hiya", "good morning", "good afternoon", "good evening", "thanks",
    "thank you", "thank you so much", "ok", "okay", "alright", "cool", "fine", "great", "yes",
    "yeah", "yep", "no", "nope", "sure", "not now", "never mind", "nevermind", "stop", "wait",
    "bye", "goodbye", "are you there", "you there", "hello are you there", "say that again",
    "say again", "come again", "pardon", "sorry", "repeat", "repeat that", "what", "huh",
}
_NOT_A_PLACE_START = {"repeat", "say", "thanks", "thank", "hello", "hi", "hey", "please", "wait"}


def is_follow_up(message: str) -> bool:
    """True when this message continues a location answer rather than starting something new.

    Kept narrow on purpose. It fires on the ways people push back on a list — "that's too far",
    "anything closer", "what about Osu" — and on a bare place name, which after "tell me the
    area" is the whole answer. Anything longer or clearly about something else is left alone,
    because capturing a real question into the wrong topic is a worse failure than the one this
    fixes.
    """
    t = " ".join(str(message or "").lower().split())
    if not t:
        return False
    # Short replies that are plainly not a place. Read as one, "Hi" got "Understood. Which
    # area are you in?" and "Say that again" got "I don't have an ATM in Say again".
    bare = " ".join(re.sub(r"[^a-z' ]", " ", t).split())
    if bare in _NOT_A_PLACE or bare.split(" ", 1)[0] in _NOT_A_PLACE_START:
        return False
    if any(w in t for w in _TOO_FAR + _ANOTHER):
        return True
    # A short reply naming somewhere. "Osu", "Kumasi", "in Accra" — an answer, not a question.
    if len(t.split()) <= 3 and "?" not in t and not any(
        q in t for q in ("what", "how", "why", "who", "when", "balance", "card", "loan")
    ):
        return True
    return False


def named_place(message: str) -> str | None:
    """The place in a follow-up, whether or not they used a preposition.

    `extract_place` needs "in"/"near" to anchor on, which is right for a full sentence and
    wrong here: after being asked for an area, people answer with the bare word.
    """
    explicit = extract_place(message)
    if explicit:
        return explicit
    t = " ".join(str(message or "").split())
    if not t:
        return None
    words = [w for w in t.replace(",", " ").split() if w.isalpha()]
    # Strip the parts of "kumasi is far from me" that are not the place.
    stop = {"is", "far", "too", "from", "me", "very", "quite", "so", "that", "thats", "its",
            "it", "the", "a", "an", "and", "or", "not", "no", "yes", "closer", "nearer",
            "close", "near", "one", "any", "anything", "something", "somewhere",
            "other", "another", "about", "what", "how", "please", "there",
            # Verbs and confirmations. Without these "Yes search" yields the place "search",
            # and the assistant goes looking for a town called Search.
            "search", "look", "find", "check", "show", "tell", "give", "help",
            "yes", "yeah", "yep", "no", "nope", "ok", "okay", "sure", "am", "in",
            "at", "live", "staying", "located", "currently", "right", "now"}
    kept = [w for w in words if w.lower() not in stop]
    if len(kept) == 1 and len(kept[0]) > 2:
        return kept[0]
    if len(kept) == 2 and all(len(k) > 2 for k in kept):
        return " ".join(kept)
    return None


async def is_about_places(db: AsyncSession, tenant_id: uuid.UUID, message: str) -> bool:
    """Is this reply really about where to go?

    Pushing back on distance ("too far", "anything closer"), a place said with "in"/"near", or a
    name that matches one of the bank's areas (allowing for a misheard spelling). A bare short
    reply is not enough on its own.
    """
    t = " ".join(str(message or "").lower().split())
    if any(w in t for w in _TOO_FAR + _ANOTHER):
        return True
    if extract_place(message):
        return True
    place = named_place(message)
    if not place:
        return False
    if await resolve_area(db, tenant_id, place) is not None:
        return True
    return _area_key(place) in {_area_key(c) for c in await city_names(db, tenant_id)}


def wants_closer(message: str) -> bool:
    t = " ".join(str(message or "").lower().split())
    return any(w in t for w in _TOO_FAR)


async def covered_places(db: AsyncSession, tenant_id: uuid.UUID, limit: int = 6) -> str:
    """The towns this bank has somewhere in, as a readable list."""
    rows = (
        await db.execute(
            select(BankLocation.city)
            .where(
                BankLocation.tenant_id == tenant_id,
                BankLocation.is_active.is_(True),
                BankLocation.city.isnot(None),
            )
            .distinct()
        )
    ).scalars().all()
    cities = sorted({str(c).strip() for c in rows if str(c or "").strip()})[:limit]
    if not cities:
        return ""
    if len(cities) == 1:
        return cities[0]
    return ", ".join(cities[:-1]) + f" and {cities[-1]}"


# ── Neighbourhoods ──────────────────────────────────────────────────────────────────────────

@dataclass
class ResolvedArea:
    """A place the customer named, matched against the bank's own list of areas it serves."""

    name: str
    city: str
    latitude: float | None
    longitude: float | None

    @property
    def has_point(self) -> bool:
        return self.latitude is not None and self.longitude is not None


def _area_key(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", str(text or "").lower()).split())


async def resolve_area(
    db: AsyncSession, tenant_id: uuid.UUID, place: str | None
) -> ResolvedArea | None:
    """Turn "Pokuase" into a city, and a point when the bank supplied one.

    Matched against the area's name and its aliases, both normalised, so spelling and case do
    not decide whether a customer gets an answer. Nothing here guesses: an area the bank has not
    listed returns None and the caller falls back to showing what it has.
    """
    key = _area_key(place)
    if not key:
        return None
    rows = (
        await db.execute(
            select(BankArea).where(
                BankArea.tenant_id == tenant_id, BankArea.is_active.is_(True)
            )
        )
    ).scalars().all()
    def _area(row) -> ResolvedArea:
        return ResolvedArea(
            name=row.name,
            city=row.city,
            latitude=float(row.latitude) if row.latitude is not None else None,
            longitude=float(row.longitude) if row.longitude is not None else None,
        )

    for row in rows:
        names = [row.name] + [str(a) for a in (row.aliases or [])]
        if any(_area_key(n) == key for n in names):
            return _area(row)
    # Close in sound, when no name matched exactly. Place names arrive by voice, and a clear
    # "Pokuase" was transcribed "Pocoase" — answered "I don't have Pocoase on my list", about an
    # area that is on the list. One clear winner only; a near-tie is not a guess worth making.
    import difflib

    spoken = _sound_key(key)
    scored = sorted(
        ((max(difflib.SequenceMatcher(None, spoken, _sound_key(_area_key(n))).ratio()
              for n in [row.name] + [str(a) for a in (row.aliases or [])]), row)
         for row in rows),
        key=lambda pair: pair[0], reverse=True,
    )
    if scored and scored[0][0] >= 0.8 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.1):
        return _area(scored[0][1])
    return None


def _sound_key(text: str) -> str:
    """A rough spoken form, so spellings that sound alike compare alike: c/k, ph/f, doubles."""
    t = text.replace("ph", "f").replace("c", "k").replace("q", "k").replace("x", "ks")
    t = re.sub(r"(.)\1+", r"\1", t)
    return t.replace(" ", "")


async def describe_position(db: AsyncSession, tenant_id: uuid.UUID, lat: float,
                            lon: float) -> str | None:
    """Where the customer is, in the bank's own area names: "Amasaman and Pokuase".

    After measuring a customer's position the assistant used to recite coordinates and then ask
    them which area they were in — they expect it to know. The nearest of the bank's areas is
    named; when the next one is nearly as close the customer is between them, and naming only
    one is a coin toss (at 5.738 N, 0.301 W: Amasaman 4.0 km, Pokuase 4.8 km — and they were
    in Pokuase). None when no area is within a sensible distance.
    """
    rows = (
        await db.execute(
            select(BankArea).where(
                BankArea.tenant_id == tenant_id, BankArea.is_active.is_(True),
                BankArea.latitude.isnot(None), BankArea.longitude.isnot(None),
            )
        )
    ).scalars().all()
    ranked = sorted(
        ((_haversine_km(lat, lon, float(r.latitude), float(r.longitude)), r.name) for r in rows),
    )
    if not ranked or ranked[0][0] > 8:
        return None
    if len(ranked) > 1 and ranked[1][0] - ranked[0][0] <= 1.5:
        return f"{ranked[0][1]} and {ranked[1][1]}"
    return ranked[0][1]


async def known_areas(db: AsyncSession, tenant_id: uuid.UUID, limit: int = 8) -> list[str]:
    """Area names to offer as examples, so the customer is not guessing at the list."""
    rows = (
        await db.execute(
            select(BankArea.name)
            .where(BankArea.tenant_id == tenant_id, BankArea.is_active.is_(True))
            .order_by(BankArea.name)
            .limit(limit)
        )
    ).scalars().all()
    return [str(r) for r in rows]


async def city_names(db: AsyncSession, tenant_id: uuid.UUID) -> list[str]:
    """The cities this bank actually has branches in."""
    rows = (
        await db.execute(
            select(BankLocation.city)
            .where(
                BankLocation.tenant_id == tenant_id,
                BankLocation.is_active.is_(True),
                BankLocation.city.isnot(None),
            )
            .distinct()
        )
    ).scalars().all()
    return sorted({str(c).strip() for c in rows if str(c or "").strip()})

# ── A named branch, and a question about its hours ───────────────────────────────────────────
# "What time does Accra Main Branch close" was answered with every branch the bank has. Two
# things were missing: nothing matched the branch by its actual name (place extraction looks for
# towns, and no preposition anchors "accra main branch"), and nothing noticed that the question
# was about hours rather than about where to go.
_HOURS_WORDS = (
    "what time", "opening hour", "opening time", "open time", "closing time", "close time",
    "hours", "open", "opens", "close", "closes", "closing", "shut", "when does", "when do",
    "still open", "open now", "open today", "open on",
)


def asks_about_hours(message: str) -> bool:
    """True when the question is about when a place is open, not where it is."""
    t = " ".join(str(message or "").lower().split())
    return bool(t) and any(w in t for w in _HOURS_WORDS)


async def location_names(db: AsyncSession, tenant_id: uuid.UUID) -> list[str]:
    """Every active location name for this tenant."""
    rows = (
        await db.execute(
            select(BankLocation.name).where(
                BankLocation.tenant_id == tenant_id, BankLocation.is_active.is_(True)
            )
        )
    ).scalars().all()
    return [str(n) for n in rows if n]


def match_location_name(message: str, names: list[str]) -> str | None:
    """Which named location the message refers to, longest match first.

    Matches on the distinctive part as well as the whole name: people write "Accra Main" and
    "Osu branch" far more often than "Accra Main Branch". Longest-first so "Accra Main Branch"
    is preferred over a bare "Accra" that would also match three other sites.
    """
    t = " ".join(str(message or "").lower().split())
    if not t:
        return None
    best: str | None = None
    best_len = 0
    for name in names:
        n = str(name).lower().strip()
        if not n:
            continue
        candidates = {n}
        # "Accra Main Branch" -> also try "accra main"
        for suffix in (" branch", " atm", " centre", " center", " agency"):
            if n.endswith(suffix):
                candidates.add(n[: -len(suffix)].strip())
        for c in candidates:
            if len(c) > 2 and c in t and len(c) > best_len:
                best, best_len = str(name), len(c)
    return best


def describe_hours(result: dict[str, Any]) -> str:
    """Answer the hours question for one place, and only that.

    ``result`` is a row from :func:`search`, which wraps the ORM object under "row" rather than
    flattening it — reading the dict directly yields nothing, which is how this first shipped
    answering "That branch, hours not recorded" for a branch whose hours are on file.
    """
    r = result.get("row") if isinstance(result, dict) else None
    if r is None:
        return "I couldn't find that branch. Tell me the area and I'll look again."
    name = getattr(r, "name", None) or "That branch"
    hours = (getattr(r, "opening_hours", None) or "").strip()
    parts = [f"**{name}**"]
    if getattr(r, "address", None):
        parts.append(f"  {r.address}")
    if getattr(r, "is_24h", False):
        parts.append("  Open 24 hours, every day.")
    elif hours:
        parts.append(f"  {hours}")
    else:
        parts.append("  We don't have opening hours recorded for that one — the number below "
                     "will get you a straight answer.")
    if getattr(r, "phone", None):
        parts.append(f"  {r.phone}")
    return "\n".join(parts)

