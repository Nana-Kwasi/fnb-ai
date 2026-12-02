"""Load a short "about the bank" section into a tenant's knowledge base.

Care could describe the bank's products and quote its policies, but could not answer the most
basic question a customer asks a bank's assistant: *who are you?* "What do you know about fnb"
matched no intent, fell through to the language model, and came back with a one-line deflection —
in front of a customer, from a bank's own app.

The assistant is forbidden from describing its employer from model memory, and rightly so: an
assistant that improvises its bank's history, ownership or regulatory standing is a compliance
incident. So it needs something of the bank's own to quote. That is this file.

REPLACE THIS BEFORE IT MEETS A CUSTOMER
---------------------------------------
The text below is deliberately conservative — ownership, regulator, and the shape of the business,
all of which are stable and publicly stated. It carries no founding date, no branch or customer
counts, no awards and no financial figures, because those change and a stale number quoted as the
bank's current word is worse than no answer.

It is still a stand-in. Every bank has approved "about us" boilerplate that its compliance team
signs off; that copy belongs here, and this exists so the assistant is not silent until it arrives.
Run with --remove to clear it.

TWO BANKS SHARE THE "FNB" NAME IN GHANA — see seed_fnb_products_kb.py for the full warning. FNB
Ghana is FirstRand's (www.firstnationalbank.com.gh); FBNBank Ghana is First Bank of Nigeria's.
Anyone refreshing this must confirm which one they are reading.

Usage:
    PYTHONPATH=. ./.venv/bin/python scripts/seed_about_kb.py --bank-name "First National Bank Ghana"
    PYTHONPATH=. ./.venv/bin/python scripts/seed_about_kb.py --bank-name "..." --dry-run
"""

import argparse
import asyncio
import os
import sys
import uuid
from pathlib import Path

from sqlalchemy import delete, func, select

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
os.chdir(BACKEND)

from app.database import AsyncAdminSessionLocal  # noqa: E402
from app.models import KnowledgeChunk, TenantBank  # noqa: E402
from app.services.knowledge_search import chunk_text, embed_texts  # noqa: E402

DOCUMENT_NAME = "fnb_ghana_about.txt"
CATEGORY = "about"

ABOUT_DOC = """\
About First National Bank Ghana. First National Bank Ghana, known to most people simply as FNB, is \
a licensed commercial bank operating in Ghana and regulated by the Bank of Ghana. We are part of \
the FirstRand Group, one of Africa's largest financial services groups, and FNB is the group's \
retail and commercial banking brand. We serve personal and business customers with everyday \
accounts, savings and investment accounts, personal and home loans, cards, insurance through our \
partners, and business and merchant services. You can bank with us in our branches, at our ATMs, \
and through Online Banking and this app, and our inContact service messages you whenever money \
moves on your account. Please note that we are not connected to FBNBank Ghana, which is a \
different bank.
"""


async def run(tenant_key: str, by_name: bool, dry_run: bool, remove: bool):
    async with AsyncAdminSessionLocal() as db:
        q = select(TenantBank)
        q = q.where(TenantBank.name == tenant_key) if by_name else q.where(TenantBank.id == uuid.UUID(tenant_key))
        bank = (await db.execute(q)).scalars().first()
        if bank is None:
            print(f"No tenant matching {tenant_key!r}.")
            return

        existing = int(
            (
                await db.execute(
                    select(func.count(KnowledgeChunk.id)).where(  # pylint: disable=not-callable
                        KnowledgeChunk.tenant_id == bank.id,
                        KnowledgeChunk.document_name == DOCUMENT_NAME,
                    )
                )
            ).scalar()
            or 0
        )
        print(f"{bank.name} ({bank.id}) — {existing} existing chunk(s) in {DOCUMENT_NAME}")

        if remove:
            if dry_run:
                print(f"[dry-run] would delete {existing} chunk(s).")
                return
            await db.execute(
                delete(KnowledgeChunk).where(
                    KnowledgeChunk.tenant_id == bank.id,
                    KnowledgeChunk.document_name == DOCUMENT_NAME,
                )
            )
            await db.commit()
            print(f"Deleted {existing} chunk(s).")
            return

        chunks = chunk_text(ABOUT_DOC)
        print(f"{len(chunks)} chunk(s) to write:")
        for i, c in enumerate(chunks):
            head = c.split(".", 1)[0]
            print(f"  {i:2}. [{len(c):3} chars] {head}")

        if dry_run:
            print("\n[dry-run] nothing written.")
            return

        # Same replace-then-insert as the ingest endpoint, so a re-run refreshes rather than
        # doubling the document.
        if existing:
            await db.execute(
                delete(KnowledgeChunk).where(
                    KnowledgeChunk.tenant_id == bank.id,
                    KnowledgeChunk.document_name == DOCUMENT_NAME,
                )
            )

        vectors = embed_texts(chunks)
        missing = [i for i, v in enumerate(vectors) if not v]
        for index, (content, vector) in enumerate(zip(chunks, vectors)):
            db.add(
                KnowledgeChunk(
                    id=uuid.uuid4(),
                    tenant_id=bank.id,
                    document_name=DOCUMENT_NAME,
                    chunk_index=index,
                    content=content,
                    # [] when the encoder could not load. Retrieval skips unembedded rows rather
                    # than scoring them, so the document would be inert — which is why this is
                    # reported below instead of passing silently.
                    embedding=vector or [],
                    category=CATEGORY,
                )
            )
        await db.commit()
        print(f"\nWrote {len(chunks)} chunk(s).")
        if missing:
            print(
                f"WARNING: {len(missing)} chunk(s) stored without an embedding "
                f"(indexes {missing}) — the encoder was unavailable, so these are NOT retrievable. "
                "Re-run once it loads."
            )


def main():
    ap = argparse.ArgumentParser(description="Seed the about-the-bank knowledge chunk")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--tenant", help="Tenant UUID")
    g.add_argument("--bank-name", help="Tenant name, e.g. 'First National Bank Ghana'")
    ap.add_argument("--dry-run", action="store_true", help="Show the chunks without writing")
    ap.add_argument("--remove", action="store_true", help="Delete this document from the tenant")
    args = ap.parse_args()
    asyncio.run(
        run(
            args.tenant or args.bank_name,
            by_name=bool(args.bank_name),
            dry_run=args.dry_run,
            remove=args.remove,
        )
    )


if __name__ == "__main__":
    main()
