"""Deciding which intent a message belongs to — and, crucially, when not to decide.

Why this exists as its own module with its own thresholds:

The previous matcher ranked candidate intents by `(shared_word_count, phrase_coverage,
string_similarity)`. Every term in that tuple is blind to *which* words are shared, and that
is the whole problem. Measured against the live intent sheet:

  "do you have access to my account?"  -> ACCOUNT_LOCKED   (shared: access, account)
  "can I get a mortgage?"              -> HUMAN_ESCALATION (shared: get -- beat MORTGAGE
                                          because "get me an agent" is a shorter phrase and
                                          therefore scored higher coverage)
  "I want to open a fixed deposit"      -> BRANCH_ATM       (shared: open, from "when does
                                          the bank open?")

In each case the correct intent existed and the signal to choose it was already being
computed and discarded: MORTGAGE's shared token scored IDF 3.43 against
HUMAN_ESCALATION's 1.49. Generic words dominated because they were counted the same as
distinctive ones.

So routing here is scored by **evidence**: the summed inverse document frequency of the
distinctive tokens a message shares with an intent's phrases, where one intent is one
document. "account", "access" and "get" appear across many intents and contribute almost
nothing; "mortgage", "overdraft" and "stolen" appear in one and carry the decision.

The second half of the job is abstention. A bank assistant that confidently answers the wrong
question is worse than one that says it is unsure, because the customer acts on the answer.
Three outcomes, not two:

  ANSWER    — one intent clears the evidence bar and is clearly ahead of the runner-up.
  AMBIGUOUS — real signal, but two or more intents are close. Ask which they meant.
  ABSTAIN   — nothing clears the bar. Say so, and offer what this assistant can actually do.

Thresholds are calibrated by `scripts/calibrate_care_routing.py` against every phrase in the
intent sheet plus the out-of-scope corpus. They are not guesses, and changing them without
re-running that script is how this regresses.
"""
from __future__ import annotations

import difflib
import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from typing import Any, Dict, List, Sequence

# ---------------------------------------------------------------------------
# Tokenisation
# ---------------------------------------------------------------------------

# Words that carry no routing signal in a bank's care channel. Kept deliberately broad: a
# token in here can never be evidence, and every one of these appears across so many intents
# that its IDF would be near zero anyway. Listing them explicitly also makes the intent of
# the filter reviewable, which a numeric threshold alone does not.
STOP_TOKENS = {
    "i", "im", "me", "my", "mine", "we", "our", "us", "you", "your", "yours",
    "they", "them", "their", "he", "she", "it", "its", "this", "that", "these", "those",
    "a", "an", "the", "to", "of", "for", "and", "or", "but", "if", "so", "as", "than",
    "in", "on", "at", "by", "with", "from", "into", "about", "over", "under",
    "is", "are", "am", "was", "were", "be", "been", "being",
    "do", "does", "did", "doing", "done",
    "can", "could", "shall", "should", "will", "would", "may", "might", "must",
    "have", "has", "had", "having",
    "please", "want", "wanted", "need", "needed", "help", "kindly", "just", "also",
    "what", "whats", "how", "why", "when", "where", "which", "who", "whom",
    "get", "got", "give", "given", "make", "made", "take", "let", "tell", "told",
    "know", "see", "show", "say", "said", "go", "going", "come",
    "any", "some", "all", "more", "most", "other", "same", "very", "much", "many",
    "now", "then", "there", "here", "again", "still", "yet", "ok", "okay",
    "bank", "banking", "file", "thing", "things", "something", "anything",
}


def normalize(text: str) -> str:
    """Lowercase, strip accents and punctuation, collapse whitespace."""
    if not text:
        return ""
    s = unicodedata.normalize("NFKD", str(text))
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^a-z0-9\s]", " ", s.lower())
    return " ".join(s.split())


def _stem(token: str) -> str:
    """Crude suffix stripping so "payments"/"payment" and "blocked"/"block" agree.

    A real stemmer would be better but adds a dependency and a load cost to every turn for a
    handful of English suffixes. Kept conservative: only strip when a reasonable stem remains,
    so "ss"/"is" endings and short words are left alone.
    """
    t = token
    for suffix in ("ing", "ed", "es", "s"):
        if len(t) > len(suffix) + 3 and t.endswith(suffix):
            if suffix == "s" and t.endswith(("ss", "us", "is")):
                continue
            return t[: -len(suffix)]
    return t


def content_tokens(text: str) -> set[str]:
    """Distinctive tokens: stop words dropped, short tokens dropped, stemmed."""
    out: set[str] = set()
    for tok in normalize(text).split():
        if len(tok) < 3 or tok.isdigit() or tok in STOP_TOKENS:
            continue
        stemmed = _stem(tok)
        if stemmed in STOP_TOKENS:
            continue
        out.add(stemmed)
    return out


# ---------------------------------------------------------------------------
# Index
# ---------------------------------------------------------------------------


@dataclass
class IntentIndex:
    """Per-intent vocabulary plus the IDF weight of every token in the corpus."""

    idf: Dict[str, float]
    vocab: Dict[str, set[str]]
    phrases: Dict[str, List[str]]

    def max_idf(self) -> float:
        return max(self.idf.values(), default=0.0)


def build_index(intents: Sequence[Dict[str, Any]]) -> IntentIndex:
    doc_freq: Counter = Counter()
    vocab: Dict[str, set[str]] = {}
    phrases: Dict[str, List[str]] = {}
    for rule in intents:
        intent_id = (rule.get("id") or "").strip()
        if not intent_id:
            continue
        words: set[str] = set()
        plist = [p for p in (rule.get("phrases") or []) if (p or "").strip()]
        for p in plist:
            words |= content_tokens(p)
        # An intent may appear in more than one source sheet; merge rather than overwrite.
        vocab.setdefault(intent_id, set()).update(words)
        phrases.setdefault(intent_id, []).extend(plist)
    for intent_id, words in vocab.items():
        for w in words:
            doc_freq[w] += 1
    n = max(1, len(vocab))
    # Smoothed IDF, so a token in every intent scores 0 rather than a small positive number.
    idf = {w: math.log(n / c) for w, c in doc_freq.items() if c}
    return IntentIndex(idf=idf, vocab=vocab, phrases=phrases)


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class IntentCandidate:
    intent_id: str
    phrase: str
    evidence: float      # summed IDF of shared distinctive tokens — the primary score
    top_idf: float       # the single most distinctive shared token
    coverage: float      # share of the phrase's own content tokens that matched
    similarity: float    # whole-string similarity, for near-verbatim paraphrases
    shared: tuple[str, ...]
    # True when the phrase's OWN most distinctive token is among the shared ones. See
    # `anchor_matched` in the routing rules for why this is the deciding test.
    anchored: bool = False

    @property
    def rank_key(self) -> tuple[float, float, float, float]:
        # Anchored candidates outrank unanchored ones outright, whatever their raw evidence.
        return (
            1.0 if self.anchored else 0.0,
            round(self.evidence, 4),
            round(self.coverage, 4),
            round(self.similarity, 4),
        )


# --- Calibrated decision thresholds ---------------------------------------------------
# See scripts/calibrate_care_routing.py. Re-run it after any change to the intent sheets.

# A message must share at least one token this distinctive with the intent before that intent
# may be answered — roughly "a token used by at most ~6 of the 31 intents". With MIN_EVIDENCE
# at 5.0 this is no longer the binding constraint (the sweep gives identical results for every
# value from 1.2 to 2.4), but it is kept as a cheap independent guard so that lowering the
# evidence floor cannot on its own re-admit decisions carried by one generic word.
MIN_TOP_IDF = 1.60

# Total evidence required, and the threshold that does nearly all the work.
#
# The maximum any SINGLE token can score is log(31/1) = 3.43, so a floor above that makes one
# shared word insufficient on its own — two corroborating words are needed. That is precisely
# what stops "who won the football last night?" (TRANSACTION_HISTORY on *last*), "help me
# balance a chemical equation" (BALANCE_INQUIRY on *balance*) and "are you human"
# (HUMAN_ESCALATION on *human*).
#
# 5.0 is the measured minimum that leaks nothing. From scripts/calibrate_care_routing.py:
#
#   evidence   in-scope   paraphrase   adversarial   out-of-scope
#     4.6       656/669      8/16         13/14        106/106
#     4.9       654/669      8/16         13/14        106/106
#     5.0       654/669      7/16       * 14/14 *      106/106   <- safe
#
# Be aware of how tight that boundary is: the last adversarial probe to fall is "do you have
# access to my account?", which scores 4.92 against ACCOUNT_LOCKED. The threshold is therefore
# pinned by a single example, so treat 5.0 as a floor rather than a finely-tuned optimum, and
# re-run the calibration whenever the intent sheet changes — new phrases move every IDF.
MIN_EVIDENCE = 5.00

# How much of the matched phrase's own content must be covered. Guards the case where a long
# message clips one word off a short phrase.
MIN_COVERAGE = 0.34

# A near-verbatim match may answer even with thin IDF evidence — the customer has effectively
# typed one of the configured phrases.
VERBATIM_SIMILARITY = 0.86

# The leader must beat the runner-up by this ratio, otherwise the message genuinely reads as
# two things and we ask instead of guessing.
AMBIGUITY_RATIO = 1.25

# Absolute floor under which we do not even offer suggestions from a candidate — below this
# the "closest" intent is noise and listing it would mislead.
MIN_SUGGESTION_EVIDENCE = 0.80


def score_candidates(message: str, index: IntentIndex) -> List[IntentCandidate]:
    """Every intent that shares anything with the message, best first."""
    msg_tokens = content_tokens(message)
    msg_norm = normalize(message)
    if not msg_norm:
        return []

    out: List[IntentCandidate] = []
    for intent_id, plist in index.phrases.items():
        best: IntentCandidate | None = None
        for phrase in plist:
            p_tokens = content_tokens(phrase)
            if not p_tokens:
                continue
            # Sets are iterated in sorted order throughout this function, and that is a
            # correctness requirement rather than tidiness. Python randomises set iteration
            # per process (PYTHONHASHSEED), so an unsorted scan makes tie-breaks depend on the
            # hash seed: the same customer question routed to a different intent on different
            # restarts of the same build. Measured before this fix, the in-scope score varied
            # 651/652/655 across three seeds. A bank cannot answer the same question two ways.
            shared: set[str] = set()
            sorted_p_tokens = sorted(p_tokens)
            for token in sorted(msg_tokens):
                if token in p_tokens:
                    shared.add(token)
                    continue
                # Fuzzy match so misspellings ("passwor", "phishng") still count. Only
                # against tokens of comparable length, so short words don't match everything.
                # Takes the FIRST match in sorted order, so which token is credited is stable.
                for pt in sorted_p_tokens:
                    if abs(len(pt) - len(token)) <= 2 and difflib.SequenceMatcher(None, token, pt).ratio() >= 0.87:
                        shared.add(pt)
                        break
            similarity = difflib.SequenceMatcher(None, msg_norm, normalize(phrase)).ratio()
            evidence = sum(index.idf.get(w, 0.0) for w in shared)
            top_idf = max((index.idf.get(w, 0.0) for w in shared), default=0.0)
            coverage = len(shared) / max(1, len(p_tokens))
            # The phrase's anchor is the token that makes it mean what it means — the most
            # distinctive word it contains. "Reset access to my account" is anchored on
            # "reset", not on "access" or "account"; "What is your mortgage rate?" on
            # "mortgage". Sharing a phrase's incidental words while missing its anchor is a
            # coincidence, not a match, and that coincidence is exactly what routed "do you
            # have access to my account?" into ACCOUNT_LOCKED.
            # sorted() so that two tokens with equal IDF always pick the same anchor.
            anchor = max(sorted_p_tokens, key=lambda w: index.idf.get(w, 0.0), default=None)
            anchored = anchor is not None and anchor in shared
            cand = IntentCandidate(
                intent_id=intent_id,
                phrase=phrase,
                evidence=evidence,
                top_idf=top_idf,
                coverage=coverage,
                similarity=similarity,
                shared=tuple(sorted(shared)),
                anchored=anchored,
            )
            if best is None or cand.rank_key > best.rank_key:
                best = cand
        if best is not None and (best.evidence > 0 or best.similarity >= VERBATIM_SIMILARITY):
            out.append(best)

    out.sort(key=lambda c: c.rank_key, reverse=True)
    return out


ANSWER = "answer"
AMBIGUOUS = "ambiguous"
ABSTAIN = "abstain"


@dataclass(frozen=True)
class RouteDecision:
    outcome: str                       # ANSWER | AMBIGUOUS | ABSTAIN
    intent_id: str | None
    candidates: List[IntentCandidate]
    reason: str

    @property
    def alternatives(self) -> List[str]:
        """Intent ids worth offering the customer, best first, deduplicated."""
        seen: set[str] = set()
        out: List[str] = []
        for c in self.candidates:
            if c.evidence < MIN_SUGGESTION_EVIDENCE:
                continue
            if c.intent_id in seen:
                continue
            seen.add(c.intent_id)
            out.append(c.intent_id)
        return out


def route(message: str, index: IntentIndex) -> RouteDecision:
    """Decide the intent, or decline to.

    Returning ABSTAIN is a success, not a failure: it is the outcome that stops a customer
    being handed a confident answer to a question they did not ask.
    """
    return decide(score_candidates(message, index), message=message, index=index)


def decide(
    candidates: List[IntentCandidate],
    *,
    message: str | None = None,
    index: IntentIndex | None = None,
    min_top_idf: float | None = None,
    min_evidence: float | None = None,
    min_coverage: float | None = None,
    ambiguity_ratio: float | None = None,
    verbatim_similarity: float | None = None,
) -> RouteDecision:
    """Apply the decision thresholds to already-scored candidates.

    Split out from ``route`` because scoring is by far the expensive half and is completely
    independent of the thresholds. The calibration sweep scores each message once and then
    evaluates a hundred threshold combinations against the cached candidates, which is the
    difference between a sweep that finishes in seconds and one that does not finish at all.
    Every parameter defaults to the module constant, so production callers use ``route``.
    """
    min_top_idf = MIN_TOP_IDF if min_top_idf is None else min_top_idf
    min_evidence = MIN_EVIDENCE if min_evidence is None else min_evidence
    min_coverage = MIN_COVERAGE if min_coverage is None else min_coverage
    ambiguity_ratio = AMBIGUITY_RATIO if ambiguity_ratio is None else ambiguity_ratio
    verbatim_similarity = VERBATIM_SIMILARITY if verbatim_similarity is None else verbatim_similarity

    if not candidates:
        return RouteDecision(ABSTAIN, None, [], "no intent shares any distinctive token")

    top = candidates[0]

    # A customer who typed (near enough) one of the configured phrases gets that intent, even
    # if its words are individually unremarkable — but only if they added nothing distinctive.
    #
    # "What's my loan balance?" scores 0.87 similarity against "What is my balance?", so this
    # branch answered it with the customer's current-account balance. One extra word changed
    # the question entirely. Near-verbatim has to mean near-identical, so an unmatched word
    # that carries real weight disqualifies it. Unknown words count as maximally distinctive:
    # a token in none of the intents ("MTN", "portfolio") is rare by definition, and treating
    # a missing IDF as zero is what let them slip through as noise.
    if top.similarity >= verbatim_similarity:
        max_idf = max(index.idf.values(), default=0.0) if index is not None else 0.0
        unmatched = content_tokens(message or "") - set(top.shared)
        intruder = next(
            (w for w in sorted(unmatched) if (index.idf.get(w, max_idf) if index else 0.0) >= min_top_idf),
            None,
        )
        if intruder is None:
            return RouteDecision(ANSWER, top.intent_id, candidates, "near-verbatim phrase match")

    # The anchor test. Without it a single shared distinctive word was enough to answer, which
    # sent "who won the football last night?" to TRANSACTION_HISTORY on "last" and "tell me
    # about the history of rome" there too, on "history". Both share a word that is rare
    # across intents yet incidental to the phrase that contains it.
    if not top.anchored:
        return RouteDecision(
            ABSTAIN, None, candidates,
            f"shared words are incidental to the matched phrase (missing its key term); "
            f"shared={top.shared}",
        )
    if top.top_idf < min_top_idf:
        return RouteDecision(
            ABSTAIN, None, candidates,
            f"shared words are too generic (best token idf {top.top_idf:.2f} < {min_top_idf})",
        )
    if top.evidence < min_evidence:
        return RouteDecision(
            ABSTAIN, None, candidates,
            f"insufficient evidence ({top.evidence:.2f} < {min_evidence})",
        )
    if top.coverage < min_coverage:
        return RouteDecision(
            ABSTAIN, None, candidates,
            f"only {top.coverage:.0%} of the matched phrase was covered (< {min_coverage:.0%})",
        )

    runner_up = next((c for c in candidates[1:] if c.intent_id != top.intent_id), None)
    if runner_up is not None and runner_up.evidence > 0:
        if top.evidence < runner_up.evidence * ambiguity_ratio:
            return RouteDecision(
                AMBIGUOUS, None, candidates,
                f"{top.intent_id} ({top.evidence:.2f}) too close to "
                f"{runner_up.intent_id} ({runner_up.evidence:.2f})",
            )

    return RouteDecision(ANSWER, top.intent_id, candidates, f"evidence {top.evidence:.2f}")
