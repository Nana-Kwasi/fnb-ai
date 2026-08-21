"""Load "how to use the app" into a tenant's knowledge base.

"How do I transact on this app?" was answered with "I don't have the instructions for using the
app", which was true and useless. The gap is not matching — it is content. Measured against the
existing corpus that question's best match is 0.312 against a 0.45 threshold, and the nearest chunk
("Digital banking and inContact") is not an answer, so no amount of paraphrasing or query rewriting
would have found one. There was nothing to find.

WHERE THIS TEXT COMES FROM — and why it is not invention
--------------------------------------------------------
Every step below was read out of the app's own source (``mobile/src/screens``, ``mobile/App.js``)
on 2026-08-18: the five tabs and their titles, the fields on the transfer form in the order they
appear, and what each screen actually does. That matters because this is the one subject where a
language model would be most fluent and most wrong — it has never seen this app, so it would
describe a plausible banking UI and send customers looking for buttons that do not exist. Teaching
customers to follow invented in-app steps is also precisely the habit that scam calls exploit.

So: when the app changes, this file is wrong and must be regenerated. It is documentation of a UI,
and it decays exactly as fast as the UI does.

Usage (from backend/):
  python scripts/seed_app_howto_kb.py --bank-name "First National Bank Ghana" --dry-run
  python scripts/seed_app_howto_kb.py --bank-name "First National Bank Ghana"
  python scripts/seed_app_howto_kb.py --bank-name "First National Bank Ghana" --remove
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

DOCUMENT_NAME = "app_how_to.txt"
CATEGORY = "how_to"

# One task per paragraph, each opening with the question a customer would actually ask, because the
# heading sentence becomes the topic name in the "what can you tell me about" menu and is the first
# thing the embedding sees.
#
# Headings are chosen to be distinguishable BY THE EMBEDDING, not just by a reader. The deposit
# paragraph was first headed "Paying money in", and "how do I pay someone" then retrieved it over
# the transfer instructions — the customer would have been told how to top up their own account
# when they wanted to send money to somebody else. Renaming it to "Depositing money into your
# account" fixed that. But the first attempt at the fix made it worse in the other direction: the
# deposit paragraph was given a line reading "to send money to someone else, use the Pay tab
# instead", and that sentence pulled "how do I send money to another account" straight back into the
# deposit chunk at 0.682. A cross-reference leaks the other topic's vocabulary into this one's
# embedding. So each paragraph now names only its own job, and the transfer paragraph carries the
# words a customer uses for it ("send money to someone else", "transfer to another account") in its
# own heading — including the customer's own generic word, "transaction". The other half of that
# lesson: "How do I transact on this app?" first landed on a paragraph headed "Getting help in the
# app", because "app" was the only strong word the vague question had and that heading was the one
# repeating it. A heading that carries a word every question contains becomes an attractor for all
# of them, so it is now "What the Support chat can do for you". Note the balance that took: the
# transfer heading keeps "in the app", because taking it out of BOTH dropped that same question to
# 0.370 — under the threshold — and it then matched nothing at all.
#
# THE LIMIT OF DOING THIS BY HAND, which is why the wording stopped here: five rounds of rewording
# each fixed one query and broke another, because one embedding has to serve "how do I pay someone",
# "how do I transfer funds" and "how do I transact on this app" at once, and moving a word towards
# any of them moves it away from the rest. These headings are the arrangement that measured best on
# the explicit phrasings. The vague long tail is handled by query expansion at retrieval time
# instead (see _expand_query in care_grounding), which is the durable fix: it changes what we look
# up rather than requiring the corpus to anticipate every way a customer might ask.
HOWTO_DOC = """\
Sending money to someone else, or transferring to another account. Open the Pay tab at the bottom \
of the screen. Choose which of your \
accounts the money should come from, type the receiver's account number, enter the amount, pick the \
currency, and enter the country code for the payment, for example GH. Then tap Transfer. We run our \
fraud checks before the money moves, and the confirmation shows you the transaction ID and the \
decision those checks reached. If a payment is held for an extra verification check, that decision \
appears here too.

Seeing your balance and your transactions. Open the Accounts tab. Your accounts are listed with the \
balance on each one, and tapping an account shows the transactions on it, newest first. You can also \
just ask me here in Support — say show my transactions, or ask about any period, and I will pull \
them up for you.

Depositing money into your account. Open the Profile tab, choose the account you want to top up, \
enter the amount and confirm the deposit. The balance on the Accounts tab updates once it goes \
through. This tops up your own balance and does not move anything to anybody else.

Setting a limit on an account. Open the Profile tab, pick the account, and enter the limit you want \
on it. Leave the limit empty if you want no limit at all. This is a good way to cap what can leave \
an account you rarely use.

What the Support chat can do for you. The Support tab is this chat. You can ask about your balance, your \
transactions for any period, anything our fraud checks have flagged, and I can send you a PDF \
statement or block a card if you need it. If you would rather speak to a person, ask for an agent \
and I will pass it on with our whole conversation attached, so you will not have to explain it \
twice.

Blocking a card from the app. Ask me here in Support to block your card and I will confirm the card \
with you before anything happens, then block it straight away. You can also call the 24-hour hotline \
if you would rather not do it yourself. Blocking is immediate, and you are not liable for anything \
spent after the card is blocked.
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
            if not dry_run:
                await db.execute(
                    delete(KnowledgeChunk).where(
                        KnowledgeChunk.tenant_id == bank.id,
                        KnowledgeChunk.document_name == DOCUMENT_NAME,
                    )
                )
                await db.commit()
            print(f"{'[dry-run] would delete' if dry_run else 'Deleted'} {existing} chunk(s).")
            return

        chunks = chunk_text(HOWTO_DOC)
        print(f"{len(chunks)} chunk(s):")
        for i, c in enumerate(chunks):
            print(f"  {i:2}. [{len(c):3} chars] {c.split('.', 1)[0]}")
        if dry_run:
            print("\n[dry-run] nothing written.")
            return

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
                    embedding=vector or [],
                    category=CATEGORY,
                )
            )
        await db.commit()
        print(f"\nWrote {len(chunks)} chunk(s).")
        if missing:
            print(
                f"WARNING: {len(missing)} chunk(s) stored without an embedding (indexes {missing}) "
                "— the encoder was unavailable, so they are NOT retrievable. Re-run once it loads."
            )


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--tenant")
    g.add_argument("--bank-name")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--remove", action="store_true")
    args = ap.parse_args()
    asyncio.run(run(args.tenant or args.bank_name, bool(args.bank_name), args.dry_run, args.remove))


if __name__ == "__main__":
    main()
