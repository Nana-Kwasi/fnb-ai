"""Load FNB Ghana's product range into a tenant's knowledge base.

Care could not answer "what products do you offer?" for any tenant, because the knowledge base
held only policies — fraud, disputes, branch hours — and the assistant is deliberately forbidden
from describing its employer's products from the model's own memory. The honest answer was a
refusal. This gives it something to quote.

PROVENANCE — this matters more than the content
-----------------------------------------------
Every product name, condition and requirement below was read from First National Bank Ghana's own
public website (www.firstnationalbank.com.gh) on 2026-08-17. It is not invented, because an
assistant that states its bank's product terms from a plausible guess is a compliance problem
rather than a rough edge.

Two traps were hit while gathering it, both worth knowing before anyone refreshes this file:

1. **Two different banks share the "FNB" name in Ghana.** FNB Ghana is
   www.firstnationalbank.com.gh (FirstRand); FBNBank Ghana is www.fbnbankghana.com (First Bank of
   Nigeria). A web search returned FBNBank's savings products described as FNB's. Only pages under
   www.firstnationalbank.com.gh were used here.
2. **www.online.firstnationalbank.com.gh serves FNB SOUTH AFRICA content.** Its "Easy Smart
   Account" page quotes R77 per month, eWallet and Pick n Pay vouchers. Ingesting that would have
   put Rand pricing and South African retail partners into a Ghanaian bank's knowledge base.

Interest rates and fees are deliberately NOT quoted. FNB publishes them as tiered by balance and
term on a rates page that changes, so a figure frozen into a chunk would be quoted to customers as
the bank's current word long after it stopped being true. The chunks say where rates come from
instead — which is how the bank itself words it. The existing policy document already owns the
overdraft, ATM-limit, transfer and statement charges; nothing here restates them, so the two
documents cannot contradict each other.

Usage (from backend/):
  python scripts/seed_fnb_products_kb.py --bank-name "First National Bank Ghana"
  python scripts/seed_fnb_products_kb.py --tenant <uuid> --dry-run
  python scripts/seed_fnb_products_kb.py --bank-name "First National Bank Ghana" --remove

Idempotent: chunks are grouped under one document_name and replaced wholesale on re-run, the same
way the ingest endpoint does it.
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

DOCUMENT_NAME = "fnb_ghana_products.txt"
CATEGORY = "product"

# One product family per paragraph. A chunk is the unit of retrieval, so a paragraph covering two
# products embeds as the average of both and matches neither well — see CHUNK_MAX_CHARS in
# knowledge_search. Each opens with its own name as a heading sentence, because the topic menu
# takes the leading sentence as the topic and _rag_snippet quotes from the start.
PRODUCTS_DOC = """\
Everyday accounts. We offer a Smart Account for everyday banking, a Future Forward account for the \
youth market, and a Lifestart Student Account for students. We also offer personal and business \
cheque accounts. Cheque accounts give access to overdraft and loan facilities. Ask us which account \
fits how you bank and we will confirm the current pricing before you open it.

Savings Account. Our Savings Account is built to grow your money while keeping it available. It \
comes with a free chip-and-PIN Visa debit card, a free Online Banking subscription, free inContact \
notifications by SMS or email for transactions over GHS 25.01, free salary and debit-order \
switching, and free electronic statements by email. You can pay in directly and reach your money \
through our branches, ATMs, Online Banking and agents. Interest is competitive and tiered, so the \
current rate depends on your balance.

32 Day Interest Plus. This account lets you invest for as long as you like and reach your money by \
giving 32 days notice. The minimum deposit is GHS 100. Your interest rate increases after the first \
32 days and again at 64 days, and all rates are tiered by balance, so the more you save the more \
you earn. If you need the money on less than 32 days notice, an early termination fee applies and \
interest is paid only for the period the money was invested.

Flexi Fixed Account. Flexi Fixed gives you the benefit of a fixed investment term while still \
letting you pay in whenever you like. The minimum deposit is GHS 100. You may make two withdrawals \
over the term of the investment, and each withdrawal may not exceed 15 percent of the balance \
available in the account. Withdrawals need at least one day notice.

Fixed Deposit, Call Deposit and 7 Day Notice Deposit. A Fixed Deposit holds your money for an \
agreed term at an agreed rate. A Call Deposit keeps your money available while it earns. A 7 Day \
Notice Deposit pays a higher return in exchange for seven days notice before you withdraw. Terms \
and current rates for all three are confirmed when you invest, and are published on our deposit \
interest rates page.

Personal loan. Our personal loan is for customers aged 18 and over, whether you need extra \
financing, want to consolidate existing debt into one repayment, or want to top up a loan you \
already have with us. You can settle early or make additional payments without any penalty. To \
apply, bring a completed application form, proof of income covering your last three months of \
payslips, or six months if your income varies, your current employment contract, and six months of \
bank statements if we are not your main bank. Your branch can confirm the full requirements.

Home loans. We offer Ghana Home Loans for buying a home, and our lending range also covers business \
loans and overdraft facilities on cheque accounts. A consultant will go through what you can borrow, \
over what term, and what it will cost you each month before you commit to anything.

Cards. Your account comes with a chip-and-PIN Visa debit card, and our cards support contactless \
payment. You can order, activate or cancel a card in Online Banking or in the app, and you can \
freeze a card yourself the moment you cannot find it.

Insurance. Through our bancassurance partners we offer Home Insurance for your property and its \
contents, Motor Insurance for your vehicle, and Travel Insurance for trips abroad. Cover terms, \
limits and premiums come from the insurer, so we will put you through to a consultant who can quote \
for your circumstances.

Digital banking and inContact. Online Banking and our app let you check balances, move money \
between your accounts, pay bills and beneficiaries, buy airtime and manage your cards at any hour. \
inContact messages you by SMS or email every time money moves on your account, which is the fastest \
way to spot a transaction you did not make. Business customers get inContact Pro. Electronic \
statements are emailed to you at no charge.

Business banking. For businesses we offer a Business Cheque Account for day-to-day trading, and \
Business Call Deposit, 7 Day Notice, Fixed Deposit and Money Market Investor accounts for surplus \
funds. We also provide Merchant Services for taking card payments, and global payments and transfer \
services for trading with suppliers and customers abroad.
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

        chunks = chunk_text(PRODUCTS_DOC)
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
    ap = argparse.ArgumentParser(description=__doc__)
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
