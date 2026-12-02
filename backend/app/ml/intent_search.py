"""Embedding-based nearest-phrase search for care intents.

Stage two of routing. `care_routing` calls this only for messages its lexical stage refused,
where the customer's words overlap none of an intent's phrases but the meaning does —
"which of your offices is closest to me" shares no token with BRANCH_ATM.

Until 2026-08-23 nothing called this module at all. The index it builds was correct and dead.
"""
import logging
from pathlib import Path
from typing import List, Tuple

logger = logging.getLogger(__name__)
DATA_DIR = Path(__file__).resolve().parent / "data"
_MODEL = None
_EMB = None
_PHRASES: List[dict] = []


def _build_phrases() -> List[dict]:
    from app.ml.care_rules_loader import load_intent_rules
    intents, _ = load_intent_rules(DATA_DIR)
    out = []
    for r in intents:
        iid = (r.get("id") or "").strip()
        if not iid:
            continue
        for p in r.get("phrases") or []:
            phrase = (p or "").strip()
            if phrase:
                out.append({"phrase": phrase, "intent": iid})
    return out


def _ensure_index() -> bool:
    global _MODEL, _EMB, _PHRASES
    if _EMB is not None:
        return True
    try:
        # Same switch as the knowledge-base encoder, and for the same reason: they are the same
        # model, and on a host without headroom loading it stalls rather than failing.
        from app.services.knowledge_search import _encoder_allowed

        if not _encoder_allowed():
            logger.info("intent_search: encoder disabled for this deployment, staying lexical")
            return False

        try:
            from sentence_transformers import SentenceTransformer
        except ImportError:
            # Optional since the dependency split: say which file supplies it rather than
            # raising a bare ImportError from three frames down.
            logger.warning(
                "intent_search: semantic routing is enabled but sentence-transformers is not "
                "installed. Install requirements-embeddings.txt, or set "
                "CARE_KB_ENCODER_ENABLED=false. Staying lexical."
            )
            return False
        _PHRASES = _build_phrases()
        if not _PHRASES:
            logger.info("intent_search: no phrases from rules, index empty")
            return False
        # Never let a cached model block on a network revision check — see
        # knowledge_search.prefer_cached_encoder for the boot hang this prevents.
        from app.services.knowledge_search import prefer_cached_encoder

        prefer_cached_encoder()
        _MODEL = SentenceTransformer("all-MiniLM-L6-v2")
        texts = [x["phrase"] for x in _PHRASES]
        _EMB = _MODEL.encode(texts, convert_to_numpy=True, normalize_embeddings=True)
        return True
    except ImportError as e:
        logger.info("intent_search: SentenceTransformer import failed: %s", e)
        return False
    except Exception as e:
        logger.warning("intent_search: index build failed (numpy/torch ABI?): %s", e, exc_info=True)
        return False


def index_ready() -> bool:
    """True only if the index is already built. Never builds one.

    The routing path calls this before anything else. Building means loading a
    sentence-transformer — hundreds of MB of torch that holds the GIL in long stretches — and
    care_routing.route() runs synchronously inside an async request handler, so a lazy load
    there would stall uvicorn's event loop for every other request including fraud scoring.
    That exact failure is documented at length in app/main.py: 50ms requests timing out past
    45 seconds. Stage two is an enhancement; it waits for a warm index rather than creating
    one at the worst possible moment.
    """
    return _EMB is not None


def warm_index() -> bool:
    """Build the index up front, from a context where blocking is safe (boot, a worker thread,
    a script). Returns whether it is now usable."""
    return _ensure_index()


def find_similar_phrases(text: str, top_k: int = 5, min_score: float = 0.3) -> List[Tuple[str, str, float]]:
    """Return [(phrase, intent, cosine_score), ...] for top_k matches."""
    if not text or not text.strip():
        return []
    if not _ensure_index():
        logger.info("intent_search: index not available, returning no hits for %r", text.strip()[:60])
        return []
    import numpy as np
    q = _MODEL.encode([text.strip()], convert_to_numpy=True, normalize_embeddings=True)[0]
    scores = np.dot(_EMB, q)
    idx = np.argsort(scores)[::-1][:top_k]
    out = []
    best = float(scores[idx[0]]) if len(idx) else None
    for i in idx:
        s = float(scores[i])
        if s < min_score:
            continue
        out.append((_PHRASES[i]["phrase"], _PHRASES[i]["intent"], s))
    # logger, not print: this is now on the routing path for every message the lexical stage
    # refuses, and a bare print per turn floods both the console and the calibration harness.
    logger.debug(
        "intent_search: text=%r hits=%d top_score=%s best_raw=%s",
        text.strip()[:60], len(out), out[0][2] if out else None, best,
    )
    return out
