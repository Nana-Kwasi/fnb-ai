"""Similarity search over a tenant's knowledge base.

One place owns the sentence-transformer used for knowledge chunks, because retrieval and
ingestion must agree on it. Cosine similarity between vectors from two different encoders is
not a smaller number — it is a meaningless one, and nothing in the output would look wrong.

Model choice matches app/ml/intent_search.py (all-MiniLM-L6-v2, 384 dimensions) so the
process loads one encoder rather than two.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Sequence

from app.observability import get_logger

_logger = get_logger(__name__)

# Same encoder as intent_search, deliberately.
EMBEDDING_MODEL = "all-MiniLM-L6-v2"
EMBEDDING_DIM = 384

# ── Loading the encoder ───────────────────────────────────────────────────────────────────
# Loading is the one thing here that fails for reasons which pass. A missing dependency never
# comes good, but "there is no memory to load a few hundred MB of torch right now" routinely
# does — and the encoder is warmed at boot, which on a single machine running the whole stack
# is exactly when memory is tightest.
#
# The old code latched one boolean the first time it tried, so a single badly-timed load left
# every knowledge base switched off for the life of the process. That failure is invisible
# from the outside: retrieval returns no chunks, and a reply with no policy attached is
# indistinguishable from a bank that has published nothing on the subject. It cost an
# afternoon of debugging a fallback that was working correctly.
#
# So a failed load is retried — but a bounded number of times and never back-to-back. An
# unbounded retry would be worse than the latch it replaces: each attempt on a memory-starved
# machine pages for minutes and deepens the very shortage it is waiting out.
EMBEDDER_MAX_ATTEMPTS = 3
EMBEDDER_RETRY_COOLDOWN_SECONDS = 300.0

_MODEL: Any | None = None
# Set only for failures that cannot come good in this process — the package is not installed,
# or its native ABI does not match. Kept distinct from having run out of attempts, because the
# two mean different things to whoever reads the log.
_MODEL_UNAVAILABLE = False
_MODEL_ATTEMPTS = 0
_MODEL_LAST_ATTEMPT = 0.0
# Guards the load. rank_by_similarity runs on a worker thread now, so two chat turns can reach
# this at once; unguarded, both would load a copy and double the peak memory that is already
# the thing failing.
_MODEL_LOCK = threading.Lock()


def prefer_cached_encoder() -> bool:
    """Make a cached encoder load without touching the network. Returns True if cache was found.

    sentence-transformers phones HuggingFace on load even when the weights are already on disk,
    to check for a newer revision. With no connectivity that check does not fail fast — it
    hangs, and because the load happens during startup the port never binds. A boot that never
    finishes is far worse than a stale revision, and this is a bank platform that must come up
    on a flaky link.

    Observed directly: a boot test stalled past ten minutes on a machine whose network had
    dropped, with the weights already cached at
    ~/.cache/huggingface/hub/models--sentence-transformers--all-MiniLM-L6-v2.

    So when the snapshot is present locally, pin HF to offline for this process. When it is
    NOT present we leave networking on, because then a download is genuinely required — and a
    clean failure there is fine, since every caller treats a missing encoder as "degrade", not
    "crash".
    """
    import os
    from pathlib import Path as _Path

    cache = _Path(
        os.getenv("HF_HOME") or (_Path.home() / ".cache" / "huggingface")
    ) / "hub" / "models--sentence-transformers--all-MiniLM-L6-v2"
    if cache.exists() and any(cache.rglob("*.safetensors")):
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
        return True
    return False



def _encoder_allowed() -> bool:
    """Whether this deployment permits loading the encoder at all.

    Read at call time rather than captured at import, so the switch takes effect on a restart
    without anything else needing to know about it. Defaults to allowed if settings cannot be
    read — a guard that fails closed would silently disable retrieval everywhere on an
    unrelated config error, which is precisely the invisible fault this module was rewritten
    to stop producing.
    """
    try:
        from app.config import settings

        return bool(getattr(settings, "care_kb_encoder_enabled", True))
    except Exception:  # noqa: BLE001
        return True


def embedder_status() -> str:
    """Why retrieval can or cannot work, without attempting a load.

    ``"loaded"`` | ``"disabled"`` (switched off for this deployment) | ``"unavailable"``
    (will never work here) | ``"exhausted"`` (out of attempts) | ``"cooling"`` (waiting out
    the gap between attempts) | ``"pending"`` (a load will be attempted on the next call).

    Anything that only wants to *report* on the encoder must use this rather than
    ``get_embedder() is not None``: under the retry policy above, asking is no longer free —
    it can spend an attempt and block on a load.
    """
    if _MODEL is not None:
        return "loaded"
    if not _encoder_allowed():
        return "disabled"
    if _MODEL_UNAVAILABLE:
        return "unavailable"
    if _MODEL_ATTEMPTS >= EMBEDDER_MAX_ATTEMPTS:
        return "exhausted"
    if (
        _MODEL_ATTEMPTS
        and (time.monotonic() - _MODEL_LAST_ATTEMPT) < EMBEDDER_RETRY_COOLDOWN_SECONDS
    ):
        return "cooling"
    return "pending"


def get_embedder() -> Any | None:
    """The shared encoder, or None when it cannot be loaded right now.

    None is not an error: callers fall back to behaviour that does not need an encoder,
    because a bank should not lose its care assistant because retrieval is down. Unlike the
    previous version, None is not necessarily permanent either — a later call may retry.
    """
    global _MODEL, _MODEL_UNAVAILABLE, _MODEL_ATTEMPTS, _MODEL_LAST_ATTEMPT

    if _MODEL is not None:
        return _MODEL
    if not _encoder_allowed():
        return None
    if embedder_status() != "pending":
        return None

    # Non-blocking on purpose: if another thread is already loading, this turn simply has no
    # knowledge base. Waiting would tie up a worker thread for the minutes a cold load can
    # take, and the reply it is for would have been sent long before it returned.
    if not _MODEL_LOCK.acquire(blocking=False):
        return None
    try:
        # The lock holder may have finished, or used the last attempt, before we got in.
        if _MODEL is not None or embedder_status() != "pending":
            return _MODEL

        _MODEL_ATTEMPTS += 1
        _MODEL_LAST_ATTEMPT = time.monotonic()
        attempt = _MODEL_ATTEMPTS

        try:
            # Import and construction share one try because what matters is the *kind* of
            # failure, not which line it came from. Importing sentence_transformers pulls in
            # torch, so an out-of-memory failure lands on the import as often as on the load —
            # treating everything raised by the import as permanent is what made the first
            # version of this retry latch on exactly the case it was written for.
            try:
                from sentence_transformers import SentenceTransformer
            except ImportError:
                logger.warning(
                    "knowledge_search: encoder enabled but sentence-transformers is not "
                    "installed. Install requirements-embeddings.txt, or set "
                    "CARE_KB_ENCODER_ENABLED=false. Retrieval stays lexical."
                )
                # Permanent here: a missing package will not appear on a retry, so mark it
                # unavailable rather than burning the remaining attempts on the same ImportError.
                _MODEL_UNAVAILABLE = True
                return None

            prefer_cached_encoder()
            _MODEL = SentenceTransformer(EMBEDDING_MODEL)
        except ImportError as exc:
            # The package is absent or its dependencies don't resolve. That will not fix itself
            # while the process lives, so spending the remaining attempts on it only delays an
            # answer we already have.
            _MODEL_UNAVAILABLE = True
            _logger.info("knowledge_embedder_unavailable", error=str(exc)[:200])
            return None
        except Exception as exc:  # noqa: BLE001 - out of memory, disk, or weight download
            retries_left = EMBEDDER_MAX_ATTEMPTS - attempt
            _logger.warning(
                "knowledge_embedder_load_failed",
                error=str(exc)[:200],
                attempt=attempt,
                max_attempts=EMBEDDER_MAX_ATTEMPTS,
                retries_left=retries_left,
                retry_after_seconds=(
                    EMBEDDER_RETRY_COOLDOWN_SECONDS if retries_left else None
                ),
            )
            _MODEL = None
            return None

        _logger.info("knowledge_embedder_loaded", attempt=attempt)
        return _MODEL
    finally:
        _MODEL_LOCK.release()


def embed_text(text: str) -> list[float] | None:
    """Unit-normalised embedding, so a dot product is the cosine similarity."""
    model = get_embedder()
    if model is None:
        return None
    s = (text or "").strip()
    if not s:
        return None
    try:
        vec = model.encode([s], convert_to_numpy=True, normalize_embeddings=True)[0]
        return [float(x) for x in vec]
    except Exception as exc:  # noqa: BLE001
        _logger.warning("knowledge_embed_failed", error=str(exc)[:200])
        return None


# Chunk sizing. A chunk is the unit of retrieval, so it should be about one thing: an
# embedding of several topics is the average of them and matches none of them well. Packing
# a 1,200-character policy into two 900-character chunks put lost-card, overdraft-fee and
# branch-hours text into the same vector, and "are you open on Saturday" retrieved the
# stolen-card paragraph — the hours were in there, just outvoted.
#
# So a paragraph is a chunk. The size below is an upper bound for splitting long ones, not a
# target to fill, and short paragraphs merge only because a fragment of a sentence has too
# little signal to embed on its own.
CHUNK_MAX_CHARS = 700
# Only a fragment this short is a merge candidate, and only if it also reads like a heading
# rather than a sentence — see _is_heading_like. A short paragraph is usually a short *topic*
# ("Lost cards. Call the hotline immediately."), and merging three of those because each is
# brief re-creates the multi-topic chunk this design exists to avoid.
CHUNK_MERGE_BELOW_CHARS = 120


def _is_heading_like(piece: str, merge_below: int) -> bool:
    """A short fragment that is a label rather than a statement.

    Length alone is not the test. "Lost cards. Call the hotline immediately and we will
    block it." is 68 characters and a complete topic; "Overdraft charges" is 17 and a title
    for the paragraph beneath it. Terminal punctuation is what separates them — a heading
    does not end in a full stop, and a sentence does.
    """
    s = (piece or "").strip()
    return bool(s) and len(s) < merge_below and not s.endswith((".", "!", "?", ":", ";"))


def chunk_text(text: str, max_chars: int = CHUNK_MAX_CHARS,
               merge_below: int = CHUNK_MERGE_BELOW_CHARS) -> list[str]:
    """Split a document into topically coherent chunks, one paragraph at a time.

    Paragraph breaks are where an author changes subject, which makes them the natural
    boundary for something that will be retrieved and quoted on its own. Paragraphs are kept
    whole: retrieval returns a chunk verbatim, and half a sentence read back to a customer
    looks like a fault.

    A paragraph longer than ``max_chars`` is split on sentence boundaries where possible and
    whitespace otherwise — never mid-word, and never truncated, because silently dropping the
    back half of a policy clause is the worse failure.
    """
    body = (text or "").strip()
    if not body:
        return []

    paragraphs = [p.strip() for p in body.replace("\r\n", "\n").split("\n\n") if p.strip()]
    if not paragraphs:
        paragraphs = [body]

    # Split anything oversized before deciding what to merge.
    sized: list[str] = []
    for para in paragraphs:
        while len(para) > max_chars:
            window = para[:max_chars]
            # Prefer a sentence end; fall back to the last space.
            cut = max(window.rfind(". "), window.rfind("! "), window.rfind("? "))
            cut = cut + 1 if cut > max_chars // 3 else window.rfind(" ")
            if cut <= 0:
                cut = max_chars
            sized.append(para[:cut].strip())
            para = para[cut:].strip()
        if para:
            sized.append(para)

    # Merge only headings into the piece that follows. A heading alone embeds to almost
    # nothing useful ("Overdraft charges" retrieves on those two words and no others), while
    # a short complete paragraph is a topic in its own right and must stay separate.
    chunks: list[str] = []
    carry = ""
    for piece in sized:
        candidate = f"{carry}\n\n{piece}".strip() if carry else piece
        if _is_heading_like(piece, merge_below) and len(candidate) <= max_chars:
            carry = candidate
            continue
        if carry and len(candidate) > max_chars:
            # Joining the carried fragment to a full-size paragraph would push the result
            # over the bound, so emit them separately. Without this check the merge could
            # produce a chunk longer than any the splitter above would ever create.
            chunks.append(carry)
            chunks.append(piece)
        else:
            chunks.append(candidate)
        carry = ""
    if carry:
        chunks.append(carry)
    return [c for c in chunks if c]


def embed_texts(texts: Sequence[str]) -> list[list[float] | None]:
    """Embed many passages in one pass, returning one vector per input, order preserved.

    Encoding a document a chunk at a time re-enters the model for every call and wastes the
    batching the encoder is built around: measured here, 200 passages took 2.88s one at a
    time against 1.19s batched. A long policy is exactly the case where that difference
    decides whether ingestion is a pause or a timeout.

    Blank inputs come back as None rather than being dropped, so the caller can still line
    results up with the chunks it sent.
    """
    model = get_embedder()
    if model is None:
        return [None] * len(texts)
    cleaned = [(i, (t or "").strip()) for i, t in enumerate(texts)]
    usable = [(i, t) for i, t in cleaned if t]
    out: list[list[float] | None] = [None] * len(texts)
    if not usable:
        return out
    try:
        vectors = model.encode(
            [t for _, t in usable],
            convert_to_numpy=True,
            normalize_embeddings=True,
            batch_size=64,
        )
    except Exception as exc:  # noqa: BLE001
        _logger.warning("knowledge_embed_batch_failed", error=str(exc)[:200])
        return out
    for (i, _), vec in zip(usable, vectors):
        out[i] = [float(x) for x in vec]
    return out


# Cosine floor below which the nearest chunk is not about the question. Calibrated against
# the live 20-chunk corpus rather than picked by feel:
#
#   query                                   score   should attach?
#   "what is the ATM withdrawal limit"      0.814   yes
#   "what are your branch opening hours"    0.749   yes
#   "my card was stolen"                    0.718   yes
#   "someone is asking me for my OTP"       0.390   yes, but see below
#   "my account is locked"                  0.383   NO  (pulled the fraud-prevention passage)
#   "do you have access to my account?"     0.272   NO  (pulled the fraud-prevention passage)
#   "what is my balance"                    0.150   NO
#   "tell me a joke"                        0.077   NO
#
# The old 0.25 admitted the bottom four, which is how an unrelated fraud-prevention paragraph
# came to be stapled onto an account-locked answer. No threshold separates 0.383 from 0.390,
# so this sits at 0.45 and accepts losing the OTP attachment: that intent's own curated
# response already covers OTP scams, and a correct answer missing an extra paragraph is far
# better than a correct answer contradicted by an irrelevant one. Raise it if the corpus grows
# and recall suffers; never lower it to chase recall.
KB_MIN_SIMILARITY = 0.45


def rank_by_similarity(
    query: str,
    chunks: Sequence[Any],
    top_k: int = 4,
    min_score: float = KB_MIN_SIMILARITY,
) -> list[Any]:
    """Return the chunks most similar to ``query``, most similar first.

    Returns [] when the query cannot be embedded — the caller then has nothing relevant to
    offer, which is the honest answer. That is better than the previous behaviour of handing
    back whichever chunks happened to be uploaded most recently: those were appended to a
    reply as though they answered the question, so an unrelated policy paragraph could be
    attached to any message at all.

    ``min_score`` exists for the same reason. Below it the nearest chunk is not about the
    question, and attaching it is worse than attaching nothing.
    """
    if not chunks:
        return []
    q = embed_text(query)
    if q is None:
        return []

    scored: list[tuple[float, Any]] = []
    for chunk in chunks:
        emb = getattr(chunk, "embedding", None)
        # Chunks written before embeddings existed, or by a different encoder, are skipped
        # rather than compared: a wrong-length vector cannot be scored and a same-length one
        # from another model would score confidently and wrongly.
        if not emb or len(emb) != len(q):
            continue
        score = sum(a * b for a, b in zip(q, emb))
        if score >= min_score:
            scored.append((score, chunk))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [c for _, c in scored[:top_k]]
