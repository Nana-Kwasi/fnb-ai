#!/usr/bin/env python3
"""Reshape a care training CSV into the format the upload endpoint accepts.

The console validates an upload against the care contract before storing anything, and that
contract requires session_id, customer_id and message_text. A file with the shape people
naturally produce — a question and a label — is rejected in full, so this fills in the two
identifier columns rather than making anyone rewrite the file.

The identifiers are synthetic on purpose. Training only reads the message and the label; the
session and customer exist so that a row from a bulk import has the same shape as a row that
came from a real conversation, and nothing downstream has to special-case which it was.

Usage:
    python scripts/prepare_care_upload.py raw.csv ready.csv
"""
from __future__ import annotations

import csv
import sys
from pathlib import Path

# The column names an export might plausibly use, in the order they are tried.
MESSAGE_KEYS = ("message_text", "text", "message", "prompt", "utterance", "query", "question")
INTENT_KEYS = ("intent", "label", "intent_name", "category", "class")


def _pick(row: dict[str, str], keys: tuple[str, ...]) -> str | None:
    lower = { (k or "").strip().lower(): v for k, v in row.items() }
    for k in keys:
        v = lower.get(k)
        if v is not None and str(v).strip():
            return str(v).strip()
    return None


def main(src: str, dst: str) -> int:
    src_path, dst_path = Path(src), Path(dst)
    if not src_path.is_file():
        print(f"No such file: {src_path}")
        return 1

    # utf-8-sig strips the byte-order mark Excel writes, which otherwise turns the first
    # header into "﻿text" and makes the message column invisible.
    with src_path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))

    if not rows:
        print("File has no data rows.")
        return 1

    out: list[dict[str, str]] = []
    skipped = 0
    for i, row in enumerate(rows, start=1):
        message = _pick(row, MESSAGE_KEYS)
        intent = _pick(row, INTENT_KEYS)
        if not message or not intent:
            skipped += 1
            continue
        out.append({
            "session_id": f"S-{i:05d}",
            # Spread rows across 200 pretend customers rather than one, so the data does not
            # look like a single person asking four hundred questions.
            "customer_id": f"CUST{(i % 200) + 1:05d}",
            "message_text": message,
            "intent": intent,
        })

    if not out:
        print("No usable rows. Expected a message column (one of: "
              f"{', '.join(MESSAGE_KEYS)}) and a label column (one of: {', '.join(INTENT_KEYS)}).")
        print(f"Columns found: {', '.join(rows[0].keys())}")
        return 1

    with dst_path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["session_id", "customer_id", "message_text", "intent"])
        w.writeheader()
        w.writerows(out)

    counts: dict[str, int] = {}
    for r in out:
        counts[r["intent"]] = counts.get(r["intent"], 0) + 1
    thin = sorted(k for k, v in counts.items() if v < 5)

    print(f"Wrote {len(out)} rows to {dst_path}")
    if skipped:
        print(f"Skipped {skipped} row(s) missing a message or a label.")
    print(f"{len(counts)} intents. Smallest counts:")
    for k, v in sorted(counts.items(), key=lambda kv: kv[1])[:8]:
        print(f"   {k:24s} {v}")
    if thin:
        print(f"Fewer than 5 examples for: {', '.join(thin)} — these will not train well.")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(__doc__)
        raise SystemExit(2)
    raise SystemExit(main(sys.argv[1], sys.argv[2]))
