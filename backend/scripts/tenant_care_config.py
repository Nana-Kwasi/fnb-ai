"""Read and change a bank's care settings — the keys inside ``tenant_banks.tone_config``.

``tone_config`` is a free-form JSON column, which is convenient for code and dangerous for
operators: a mistyped key is not an error, it is silently ignored, and the setting quietly keeps its
default forever. ``escalationMode`` instead of ``escalation_mode`` means a bank believes its agent
queue is switched on while every customer is being told to phone instead — and nothing anywhere
reports that.

So this tool knows the keys. Setting one that isn't in KEYS is refused, values are checked against
what the code actually accepts, and `--show` prints the effective configuration including the
defaults that apply when a key is absent — because "not set" is invisible in the database and is
exactly what an operator needs to see.

Usage (from backend/):
  python scripts/tenant_care_config.py --bank-name "First National Bank Ghana" --show
  python scripts/tenant_care_config.py --bank-name "..." --set push_mode=live
  python scripts/tenant_care_config.py --bank-name "..." --set support_phone="0800 100 100"
  python scripts/tenant_care_config.py --bank-name "..." --unset push_mode
  python scripts/tenant_care_config.py --list
"""
import argparse
import asyncio
import json
import os
import sys
import uuid
from pathlib import Path

from sqlalchemy import select

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
os.chdir(BACKEND)

from app.database import AsyncAdminSessionLocal  # noqa: E402
from app.models import TenantBank  # noqa: E402

# Every care key the engine reads, what it does, and what happens when it is absent. The defaults
# here are the ones in the code — if they drift apart this file is wrong, so they are named
# together deliberately.
KEYS = {
    "bank_name": ("How the assistant refers to the bank", "your bank", None),
    "timezone": ("Timezone for dates shown to customers", "Africa/Accra", None),
    "support_phone": ("Number given when a customer needs a person", "(none — points at the app)", None),
    "support_email": ("Support email", "(none)", None),
    "support_phone_24h": (
        "Out-of-hours number. Separate from support_phone on purpose: pointing someone "
        "reporting fraud at a line that rings out at 2am is worse than saying the office is shut",
        "(none — no urgent line offered)",
        None,
    ),
    "support_hours": ("Opening hours as a sentence, shown to customers", "(not mentioned)", None),
    "closing_message": ("Sign-off when a conversation ends", "(a generic thank-you)", None),
    "escalation_mode": (
        "Where handoffs go: 'queue' (your agent inbox) or 'contact_only' (phone/email, no queue)",
        "contact_only",
        ("queue", "contact_only", "live"),
    ),
    "escalation_hours": (
        "When agents are available — JSON: {timezone, weekly:{mon:[open,close]...}, holidays:[]}",
        "always open",
        None,
    ),
    "push_mode": (
        "Notifications: 'live' sends, 'mirror' records without sending, 'disabled' is off",
        "mirror",
        ("live", "mirror", "disabled"),
    ),
    "care_humanize_replies": ("Let the LLM rephrase matched replies", "off", None),
    "care_model_threshold": ("Confidence needed before the intent model relabels a turn", "0.5", None),
    "care_max_suggestions": ("How many suggestion chips to offer", "5", None),
}


def _parse_value(raw: str):
    """Numbers, booleans and JSON objects survive; everything else stays a string."""
    text = raw.strip()
    low = text.lower()
    if low in ("true", "false"):
        return low == "true"
    if text.startswith(("{", "[")):
        return json.loads(text)
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        pass
    return text


async def run(key: str, by_name: bool, show: bool, sets: list[str], unsets: list[str], list_all: bool):
    async with AsyncAdminSessionLocal() as db:
        if list_all:
            banks = (await db.execute(select(TenantBank).order_by(TenantBank.name))).scalars().all()
            for bank in banks:
                cfg = bank.tone_config or {}
                care = [k for k in cfg if k in KEYS]
                print(f"  {bank.name:32} {len(care)} care key(s)  id={bank.id}")
            return

        stmt = select(TenantBank)
        stmt = stmt.where(TenantBank.name == key) if by_name else stmt.where(TenantBank.id == uuid.UUID(key))
        bank = (await db.execute(stmt)).scalars().first()
        if bank is None:
            print(f"No tenant matching {key!r}.")
            return

        cfg = dict(bank.tone_config or {})
        changed = False

        for pair in sets:
            if "=" not in pair:
                print(f"  ! {pair!r} is not name=value")
                continue
            name, _, raw = pair.partition("=")
            name = name.strip()
            if name not in KEYS:
                # The whole point of this script. A typo here would otherwise be silent.
                print(f"  ! unknown key {name!r}. Known: {', '.join(sorted(KEYS))}")
                continue
            value = _parse_value(raw)
            allowed = KEYS[name][2]
            if allowed and value not in allowed:
                print(f"  ! {name} must be one of {allowed}, not {value!r}")
                continue
            cfg[name] = value
            changed = True
            print(f"  set {name} = {json.dumps(value) if isinstance(value, (dict, list)) else value}")

        for name in unsets:
            if name in cfg:
                cfg.pop(name)
                changed = True
                print(f"  unset {name} (falls back to: {KEYS.get(name, ('', '?', None))[1]})")
            else:
                print(f"  {name} was not set")

        if changed:
            bank.tone_config = cfg
            await db.commit()

        if show or changed:
            print(f"\n{bank.name} — effective care settings")
            print(f"{'key':24} {'value':34} source")
            print("-" * 78)
            for name, (description, default, _allowed) in KEYS.items():
                if name in cfg:
                    value = cfg[name]
                    rendered = json.dumps(value) if isinstance(value, (dict, list)) else str(value)
                    source = "set"
                else:
                    rendered, source = str(default), "default"
                print(f"{name:24} {rendered[:34]:34} {source}")
            unknown = [k for k in cfg if k not in KEYS]
            if unknown:
                print(f"\nOther keys on this tenant (not care settings): {', '.join(sorted(unknown))}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--tenant", help="Tenant UUID")
    g.add_argument("--bank-name", help="Tenant name")
    g.add_argument("--list", action="store_true", dest="list_all", help="List tenants")
    ap.add_argument("--show", action="store_true", help="Show effective settings, defaults included")
    ap.add_argument("--set", action="append", default=[], metavar="key=value")
    ap.add_argument("--unset", action="append", default=[], metavar="key")
    args = ap.parse_args()
    asyncio.run(
        run(
            args.tenant or args.bank_name or "",
            by_name=bool(args.bank_name),
            show=args.show or not (args.set or args.unset),
            sets=args.set,
            unsets=args.unset,
            list_all=args.list_all,
        )
    )


if __name__ == "__main__":
    main()
