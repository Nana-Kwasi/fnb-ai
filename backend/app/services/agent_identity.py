"""What the customer is allowed to see when a person joins their conversation.

``care_escalations.assigned_to`` is an identifier — an email, sometimes an internal user id — and
it was being rendered straight into the customer's chat. A customer waiting for help watched
"b728a3da-584e-4de8-b629-0bafca9d14cc · human agent" arrive above the message, which reads as a
system fault at exactly the moment the bank most needs to look like it has people.

Two rules here:

* The customer sees a **first name**, never an email address or an id. An agent's work address is
  internal information, and publishing it to every customer they help is how support staff end up
  personally targeted.
* When there is no name to show, say "Customer care" rather than inventing one. A generic label is
  honest; "Sarah" attached to whoever happened to pick up the case is not.

The console is a different audience and keeps the full identifier — an operations lead needs to
know exactly which account holds a case.
"""
from __future__ import annotations

import re
import uuid
from typing import Dict, Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.platform_user import PlatformUser

FALLBACK = "Customer care"

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


# Beyond this, a separator-free local part is almost certainly a whole name run together
# ("franciskontoh") rather than a first name, and there is no safe way to split it. Showing it
# would put "Franciskontoh" in front of a customer, so the generic label wins.
_MAX_DERIVED_NAME = 12


def _humanise(local_part: str) -> str:
    """"ama.mensah" → "Ama", "agent01" → "Agent", "franciskontoh4" → "" (use the fallback)."""
    cleaned = re.split(r"[._\-+]", local_part.strip())
    first = next((p for p in cleaned if p), "")
    # A trailing counter is part of the login, not the name.
    first = re.sub(r"\d+$", "", first)
    if not first or not first.isalpha() or len(first) > _MAX_DERIVED_NAME:
        return ""
    return first[:1].upper() + first[1:].lower()


async def display_names(db: AsyncSession, identifiers: Iterable[str | None]) -> Dict[str, str]:
    """Map each ``assigned_to`` value to the name the customer should see.

    Resolved in one query rather than per message: a transcript can carry many agent messages, and
    a lookup per bubble turns a chat load into a burst of round trips.
    """
    wanted = {str(i) for i in identifiers if i}
    if not wanted:
        return {}

    out: Dict[str, str] = {}
    ids: list[uuid.UUID] = []
    by_email: Dict[str, str] = {}
    for value in wanted:
        if _UUID_RE.match(value):
            try:
                ids.append(uuid.UUID(value))
            except ValueError:
                out[value] = FALLBACK
        else:
            # An email or login. Look the account up first — a name somebody actually typed
            # beats anything derived from an address — and only guess if there isn't one.
            by_email[value] = value

    if ids:
        rows = (
            await db.execute(select(PlatformUser).where(PlatformUser.id.in_(ids)))
        ).scalars().all()
        found = {str(r.id): r for r in rows}
        for value in wanted:
            if value in out:
                continue
            user = found.get(value)
            out[value] = _from_user(user) or FALLBACK

    if by_email:
        rows = (
            await db.execute(
                select(PlatformUser).where(PlatformUser.email.in_(list(by_email.values())))
            )
        ).scalars().all()
        found_by_email = {r.email.lower(): r for r in rows}
        for value in by_email:
            user = found_by_email.get(str(value).lower())
            out[value] = (
                _from_user(user)
                or _humanise(str(value).split("@", 1)[0] if "@" in str(value) else str(value))
                or FALLBACK
            )

    return out


def _from_user(user: PlatformUser | None) -> str:
    """The name this agent's account carries, if anyone has set one.

    Only the first word reaches the customer. A bank fills in "Ama Mensah" because that is who
    the person is; the customer is shown "Ama", for the same reason the email local part was
    never published — a full name plus a bank plus a case reference is enough to find somebody.
    """
    if user is None:
        return ""
    name = " ".join(str(getattr(user, "display_name", "") or "").split())
    if name:
        first = name.split(" ")[0]
        return first[:1].upper() + first[1:] if first else ""
    # No name on the account: fall back to the address, which usually cannot be split safely.
    return _humanise(user.email.split("@", 1)[0]) if user.email else ""


async def display_name(db: AsyncSession, identifier: str | None) -> str:
    """The single-value form. Returns the fallback for anything unresolvable."""
    if not identifier:
        return FALLBACK
    return (await display_names(db, [identifier])).get(str(identifier), FALLBACK)
