#!/usr/bin/env python3
"""Which environment variables are secrets, so they can be moved into AWS Secrets Manager.

Prints **names only, never values**. The point is to produce the list an operator needs in order
to create the secret and wire it into a task definition, not to move credentials through a
terminal, a shell history file or a log.

    python scripts/secrets_manifest.py            # the list, grouped
    python scripts/secrets_manifest.py --tf       # ECS task-definition `secrets` block
    python scripts/secrets_manifest.py --check    # which are missing from this environment

The values are copied once, by a person, into the console or with `aws secretsmanager put-secret-value`.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

#: Anything whose name matches is treated as a secret. Deliberately broad — a false positive
#: costs one unnecessary Secrets Manager entry, a false negative leaves a credential in plain
#: environment configuration.
_SECRET_NAME = re.compile(
    r"(KEY|SECRET|PASSWORD|TOKEN|CREDENTIAL|DSN|_PWD)$|^(DATABASE_URL|ADMIN_DATABASE_URL)$"
)

#: Named explicitly because their names do not look like secrets but their values are.
_ALSO_SECRET = {"CARE_LLM_API_KEY", "BANKAI_API_KEY", "SMTP_CREDENTIALS"}

#: Names that match the pattern but are switches, not secrets.
_NOT_SECRET = {"ADMIN_LEGACY_TOKEN_AUTH", "CARE_KB_ENCODER_ENABLED", "CARE_TRANSLATE_ENABLED"}

GROUPS = {
    "database": ("DATABASE_URL", "ADMIN_DATABASE_URL", "READ_REPLICA_DATABASE_URL"),
    "signing": ("SECRET_KEY", "CARE_JWT_SECRET", "CONNECTOR_SECRET_KEY"),
    "service-to-service": ("CORE_BANKING_SERVICE_KEY", "BANKAI_API_KEY"),
    "model providers": ("CARE_LLM_API_KEY",),
    "notifications": ("SMTP_CREDENTIALS",),
}


def names_from_env_file(path: Path) -> list[str]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name = line.split("=", 1)[0].strip()
        if name in _NOT_SECRET:
            continue
        if _SECRET_NAME.search(name) or name in _ALSO_SECRET:
            out.append(name)
    return sorted(set(out))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tf", action="store_true", help="emit an ECS task-definition secrets block")
    ap.add_argument("--check", action="store_true", help="report which are missing from this environment")
    ap.add_argument("--arn", default="arn:aws:secretsmanager:REGION:ACCOUNT:secret:tiger-eye")
    args = ap.parse_args()

    root = Path(__file__).resolve().parents[1]
    names = names_from_env_file(root / ".env")
    names += names_from_env_file(root.parent / "core-banking" / "backend" / ".env")
    names = sorted(set(names))

    if args.tf:
        block = [{"name": n, "valueFrom": f"{args.arn}:{n}::"} for n in names]
        print(json.dumps({"secrets": block}, indent=2))
        return 0

    if args.check:
        # The app loads .env at import, so a bare shell always looks like everything is missing.
        # Read the same files it reads, and say which source answered — "set in .env" and "set in
        # the environment" are the difference between a laptop and a task definition.
        from_files: dict[str, str] = {}
        for f in (root / ".env", root.parent / "core-banking" / "backend" / ".env"):
            if not f.exists():
                continue
            for line in f.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    if v.strip():
                        from_files[k.strip()] = "env file"

        missing = []
        for n in names:
            if (os.getenv(n) or "").strip():
                print(f"  {'environment':<14} {n}")
            elif n in from_files:
                print(f"  {'env file':<14} {n}")
            else:
                print(f"  {'MISSING':<14} {n}")
                missing.append(n)
        print(f"\n  {len(names) - len(missing)}/{len(names)} available"
              + (f"; {len(missing)} not configured anywhere" if missing else ""))
        print("  In a container, every one of these should read 'environment', injected from")
        print("  Secrets Manager. An env file is a laptop convenience and must not ship.")
        return 1 if missing else 0

    grouped = {g: [n for n in members if n in names] for g, members in GROUPS.items()}
    listed = {n for v in grouped.values() for n in v}
    grouped["other"] = [n for n in names if n not in listed]

    print(f"{len(names)} secrets to move into Secrets Manager. Names only — no values printed.\n")
    for group, members in grouped.items():
        if not members:
            continue
        print(f"  {group}")
        for n in members:
            print(f"    {n}")
        print()
    print("Create one secret holding all of them as JSON, then reference each key from the task")
    print("definition (see --tf). One secret per service keeps the IAM policy readable; one key")
    print("per variable keeps a rotation from restarting everything that shares it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
