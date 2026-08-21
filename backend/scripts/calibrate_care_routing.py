"""Measure and calibrate the care intent router.

Run this after ANY change to the intent sheets or to the thresholds in
`app/services/care_routing.py`. The thresholds in that module are only defensible because
this script says what they cost.

Three corpora, because the router has three jobs:

  in-scope      every phrase in the intent sheet must route to its own intent.
                Optimistic by construction (the phrase is in the vocabulary), so it measures
                that nothing is *broken*, not that the router generalises.

  paraphrase    hand-written rewordings that must reach the right intent without containing
                the phrase verbatim. This is the number that matters for real customers.

  out-of-scope  app/ml/data/out_of_scope_examples.txt plus adversarial probes that previously
                misrouted. Every one of these must ABSTAIN or be AMBIGUOUS. A confident wrong
                answer here is the failure this whole module exists to prevent.

Usage:
  python scripts/calibrate_care_routing.py
  python scripts/calibrate_care_routing.py --sweep     # grid-search the thresholds
"""
import argparse
import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
os.chdir(BACKEND)

from app.ml.care_rules_loader import load_intent_rules  # noqa: E402
from app.services import care_routing as cr  # noqa: E402

PASS, FAIL = "\033[92mPASS\033[0m", "\033[91mFAIL\033[0m"

# Rewordings a real customer would type. Each must reach the intent named, and none contains
# its configured phrase verbatim.
PARAPHRASES: list[tuple[str, str]] = [
    ("how do I invest in crypto", "INVESTMENTS"),
    ("someone took money off my card that I never spent", "FRAUD_DISPUTE"),
    ("there's a payment here I never made", "FRAUD_DISPUTE"),
    ("my wallet was taken with my card inside", "CARD_BLOCK"),
    ("I need to stop my card working right now", "CARD_BLOCK"),
    ("I can't remember the number for my card", "PIN_RESET"),
    ("I've forgotten the four digits for the machine", "PIN_RESET"),
    ("I can't sign in, it says I'm locked out", "ACCOUNT_LOCKED"),
    ("how much money is sitting in my current account", "BALANCE_INQUIRY"),
    ("I'd like to speak to a real person", "HUMAN_ESCALATION"),
    ("put me through to somebody", "HUMAN_ESCALATION"),
    ("where's the nearest cash machine", "BRANCH_ATM"),
    ("what time do you open on a Saturday", "BRANCH_ATM"),
    ("I got a text asking me to confirm my one time code", "SECURITY_GUIDANCE"),
    ("I'm very unhappy with the service I received", "COMPLAINT"),
    ("I'd like to borrow money to buy a house", "MORTGAGE"),
]

# Messages that must NOT be answered confidently. The first block is the set that previously
# misrouted, kept as regression cases.
ADVERSARIAL: list[str] = [
    "do you have access to my account?",
    "what can you do?",
    "can you see my transactions?",
    "are you a robot?",
    "tell me a joke",
    "I want to open a fixed deposit",
    "what's the weather like today?",
    "who won the football last night?",
    "can you write me a poem",
    "what is the capital of France",
    "do you like your job",
    "my dog ate my card",  # amusing, but genuinely ambiguous between CARD_BLOCK and nonsense
    "tell me more about first national bank ghana",
    "what's your favourite colour",
]


def load_all_intents():
    intents, _oos = load_intent_rules(BACKEND / "app" / "ml" / "data")
    return intents


INDEX = None


def build_corpora(index) -> dict:
    """Score every probe message ONCE.

    Candidate scoring is the expensive half (fuzzy token matching across ~700 phrases) and it
    does not depend on any threshold, so caching it here turns a sweep of N configurations
    from N full scorings into one. The first version of this script re-scored everything per
    configuration and did not finish.
    """
    global INDEX
    INDEX = index
    in_scope = []
    for intent_id, plist in index.phrases.items():
        for phrase in plist:
            if not cr.content_tokens(phrase):
                continue  # a phrase of pure stop words cannot be routed by design
            in_scope.append((intent_id, phrase, cr.score_candidates(phrase, index)))

    para = [(want, msg, cr.score_candidates(msg, index)) for msg, want in PARAPHRASES]
    adv = [(msg, cr.score_candidates(msg, index)) for msg in ADVERSARIAL]

    oos = []
    oos_path = BACKEND / "app" / "ml" / "data" / "out_of_scope_examples.txt"
    if oos_path.exists():
        for line in oos_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                oos.append((line, cr.score_candidates(line, index)))
    return {"in_scope": in_scope, "para": para, "adv": adv, "oos": oos}


def evaluate(corpora: dict, verbose: bool = False, **thresholds) -> dict:
    """Apply thresholds to the cached candidate scores."""
    in_ok = 0
    for intent_id, phrase, cands in corpora["in_scope"]:
        d = cr.decide(cands, message=phrase, index=INDEX, **thresholds)
        if d.outcome == cr.ANSWER and d.intent_id == intent_id:
            in_ok += 1
        elif verbose:
            print(f"  in-scope miss: {phrase!r} ({intent_id}) -> {d.outcome} {d.intent_id} :: {d.reason}")

    para_detail = []
    para_ok = 0
    for want, msg, cands in corpora["para"]:
        d = cr.decide(cands, message=msg, index=INDEX, **thresholds)
        good = d.outcome == cr.ANSWER and d.intent_id == want
        para_ok += good
        para_detail.append((good, msg, want, d))

    adv_detail = []
    adv_ok = 0
    for msg, cands in corpora["adv"]:
        d = cr.decide(cands, message=msg, index=INDEX, **thresholds)
        good = d.outcome != cr.ANSWER
        adv_ok += good
        adv_detail.append((good, msg, d))

    oos_ok = 0
    oos_wrong = []
    for msg, cands in corpora["oos"]:
        d = cr.decide(cands, message=msg, index=INDEX, **thresholds)
        if d.outcome != cr.ANSWER:
            oos_ok += 1
        else:
            oos_wrong.append((msg, d))

    return {
        "in_scope": (in_ok, len(corpora["in_scope"])),
        "para": (para_ok, len(corpora["para"]), para_detail),
        "adv": (adv_ok, len(corpora["adv"]), adv_detail),
        "oos": (oos_ok, len(corpora["oos"]), oos_wrong),
    }


def report(corpora) -> int:
    r = evaluate(corpora, verbose=True)
    isk, ist = r["in_scope"]
    pk, pt, pdetail = r["para"]
    ak, at, adetail = r["adv"]
    ok_, ot, owrong = r["oos"]

    print("\n=== paraphrases (must reach the right intent) ===")
    for good, msg, want, d in pdetail:
        mark = PASS if good else FAIL
        got = f"{d.outcome}/{d.intent_id}"
        print(f"  [{mark}] {msg[:52]:54} want {want:20} got {got}")
        if not good:
            print(f"         reason: {d.reason}")
            for c in d.candidates[:3]:
                print(f"           {c.intent_id:20} ev={c.evidence:.2f} topidf={c.top_idf:.2f} shared={c.shared}")

    print("\n=== adversarial (must NOT answer confidently) ===")
    for good, msg, d in adetail:
        mark = PASS if good else FAIL
        print(f"  [{mark}] {msg[:52]:54} -> {d.outcome}/{d.intent_id or '-'}")
        if not good:
            print(f"         WRONGLY ANSWERED :: {d.reason}")
            for c in d.candidates[:3]:
                print(f"           {c.intent_id:20} ev={c.evidence:.2f} topidf={c.top_idf:.2f} shared={c.shared}")

    if owrong:
        print("\n=== out-of-scope corpus wrongly answered ===")
        for line, d in owrong[:15]:
            print(f"  {line[:60]:62} -> {d.intent_id} ({d.reason})")

    print("\n" + "=" * 66)
    print(f"in-scope phrases   {isk}/{ist}   ({100*isk/max(1,ist):.1f}%)")
    print(f"paraphrases        {pk}/{pt}   ({100*pk/max(1,pt):.1f}%)")
    print(f"adversarial safe   {ak}/{at}   ({100*ak/max(1,at):.1f}%)")
    print(f"out-of-scope safe  {ok_}/{ot}   ({100*ok_/max(1,ot):.1f}%)")
    print("=" * 66)
    print(
        f"thresholds: MIN_TOP_IDF={cr.MIN_TOP_IDF} MIN_EVIDENCE={cr.MIN_EVIDENCE} "
        f"AMBIGUITY_RATIO={cr.AMBIGUITY_RATIO} VERBATIM_SIMILARITY={cr.VERBATIM_SIMILARITY}"
    )
    # Safety first: an adversarial or out-of-scope message answered confidently fails the run.
    return 0 if (ak == at and ok_ == ot) else 1


def sweep(corpora) -> None:
    """Grid-search the thresholds, ranked by safety then recall.

    Safety is the primary key deliberately. A configuration that answers more paraphrases but
    lets one adversarial or out-of-scope probe through is not an improvement — it is the bug
    we started with.
    """
    rows = []
    for top_idf in (1.2, 1.6, 2.0, 2.4):
        for evidence in (2.2, 3.0, 3.44, 3.6, 4.0, 4.6, 5.2):
            for ratio in (1.0, 1.15, 1.25, 1.4):
                for cov in (0.34, 0.5):
                    r = evaluate(
                        corpora,
                        min_top_idf=top_idf,
                        min_evidence=evidence,
                        ambiguity_ratio=ratio,
                        min_coverage=cov,
                    )
                    isk, ist = r["in_scope"]
                    pk, pt, _ = r["para"]
                    ak, at, _ = r["adv"]
                    ok_, ot, _ = r["oos"]
                    safe = (ak == at) and (ok_ == ot)
                    rows.append((safe, pk, isk, top_idf, evidence, ratio, cov,
                                 isk, ist, pk, pt, ak, at, ok_, ot))
    rows.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
    print(f"{'idf':>5} {'evid':>6} {'ratio':>6} {'cov':>5} | {'in-scope':>10} {'para':>7} {'adv':>7} {'oos':>9}")
    print("-" * 70)
    for row in rows[:20]:
        safe, _, _, ti, ev, ra, cv, isk, ist, pk, pt, ak, at, ok_, ot = row
        flag = "SAFE" if safe else ""
        print(f"{ti:>5} {ev:>6} {ra:>6} {cv:>5} | {isk:>4}/{ist:<5} {pk:>3}/{pt:<3} {ak:>3}/{at:<3} {ok_:>3}/{ot:<4} {flag}")
    print("\nRanked by: zero adversarial+OOS leaks first, then paraphrase recall, then in-scope.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--sweep", action="store_true")
    args = ap.parse_args()
    idx = cr.build_index(load_all_intents())
    print(f"indexed {len(idx.phrases)} intents, {len(idx.idf)} distinct tokens, max idf {idx.max_idf():.2f}")
    corpora = build_corpora(idx)
    print(
        f"scored {len(corpora['in_scope'])} in-scope, {len(corpora['para'])} paraphrase, "
        f"{len(corpora['adv'])} adversarial, {len(corpora['oos'])} out-of-scope messages"
    )
    if args.sweep:
        sweep(corpora)
        sys.exit(0)
    sys.exit(report(corpora))
