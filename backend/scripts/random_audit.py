"""Draw and report the random-review sample. See app/services/random_audit.py for why.

    # draw 100 transactions a reviewer should look at this week
    python scripts/random_audit.py draw --tenant <uuid> --n 100 --days 7

    # what the audited sample says about prevalence and true recall
    python scripts/random_audit.py report --tenant <uuid>

    # record a verdict (normally the fraud desk does this; here for scripted backfill)
    python scripts/random_audit.py verdict --tenant <uuid> --txn <uuid> --fraud
    python scripts/random_audit.py verdict --tenant <uuid> --txn <uuid> --legit

`draw` writes nothing. It prints ids for a human to work, because the value of this sample is
entirely in a person actually looking — a script that marked them reviewed would produce the
same statistics with none of the information.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
os.chdir(BACKEND)

from app.database import AsyncAdminSessionLocal as Session  # noqa: E402
from app.services import random_audit as ra  # noqa: E402


async def cmd_draw(args) -> int:
    async with Session() as db:
        sample = await ra.draw_sample(
            db, args.tenant, n=args.n, days=args.days, seed=args.seed
        )
    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["transaction_id", "verdict_fraud_or_legit", "reviewer", "notes"])
            for tid in sample.transaction_ids:
                w.writerow([tid, "", "", ""])
        print(f"wrote {len(sample.transaction_ids)} rows to {args.csv}")
    else:
        print(json.dumps(sample.as_dict(), indent=2))
    if sample.eligible_population and len(sample.transaction_ids) < args.n:
        print(
            f"\nNOTE: asked for {args.n}, drew {len(sample.transaction_ids)} — the eligible "
            f"population in the last {args.days} days is {sample.eligible_population}.",
            file=sys.stderr,
        )
    return 0


async def cmd_report(args) -> int:
    async with Session() as db:
        prev = await ra.estimate_prevalence(db, args.tenant)
        rec = await ra.unbiased_recall(db, args.tenant)

    print("=== Prevalence (unbiased, from randomly audited rows only) ===")
    if prev.get("status") == "ok":
        print(f"  {prev['confirmed_fraud']}/{prev['audited']} audited were fraud")
        print(f"  prevalence  {prev['prevalence']*100:.3f}%  "
              f"(95% CI {prev['ci95_low']*100:.3f}% – {prev['ci95_high']*100:.3f}%)")
    else:
        print(f"  {prev.get('note')}")

    print("\n=== True recall (of randomly found fraud, how much did the system flag?) ===")
    if rec.get("status") == "ok":
        print(f"  caught {rec['caught_by_system']}/{rec['audited_frauds']}, missed {rec['missed']}")
        print(f"  recall  {rec['recall']*100:.1f}%  "
              f"(95% CI {rec['ci95_low']*100:.1f}% – {rec['ci95_high']*100:.1f}%)")
    else:
        print(f"  {rec.get('note')}")

    print(
        "\nUntil both say ok, the model card's prevalence stays a LOWER BOUND and its TPR stays\n"
        "a statement about reviewed traffic rather than about the stream."
    )
    return 0


async def cmd_verdict(args) -> int:
    async with Session() as db:
        await ra.record_verdict(
            db, args.tenant, args.txn, is_fraud=args.fraud, notes=args.notes
        )
        await db.commit()
    print(f"recorded {'FRAUD' if args.fraud else 'LEGIT'} for {args.txn} (source={ra.AUDIT_SOURCE})")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("draw", help="draw a random sample to review")
    d.add_argument("--tenant", required=True)
    d.add_argument("--n", type=int, default=100)
    d.add_argument("--days", type=int, default=7)
    d.add_argument("--seed", type=int, default=None, help="makes the draw reproducible")
    d.add_argument("--csv", help="write a review worksheet here instead of printing json")

    r = sub.add_parser("report", help="prevalence and true recall from audited rows")
    r.add_argument("--tenant", required=True)

    v = sub.add_parser("verdict", help="record one audit verdict")
    v.add_argument("--tenant", required=True)
    v.add_argument("--txn", required=True)
    g = v.add_mutually_exclusive_group(required=True)
    g.add_argument("--fraud", action="store_true")
    g.add_argument("--legit", dest="fraud", action="store_false")
    v.add_argument("--notes")

    args = ap.parse_args()
    return asyncio.run({"draw": cmd_draw, "report": cmd_report, "verdict": cmd_verdict}[args.cmd](args))


if __name__ == "__main__":
    sys.exit(main())
