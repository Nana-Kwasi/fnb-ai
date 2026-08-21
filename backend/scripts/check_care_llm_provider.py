"""Verify whichever care LLM backend is configured, and measure what it actually costs.

Written for the move from the local GGUF to a hosted endpoint. The question that decides
whether the move was worth it is not "does it answer" but "how long until the customer sees
the first word", so this measures time-to-first-token separately from total latency — on the
laptop those were nearly the same number (decode was the wall), and on a hosted GPU they
should not be.

Run from backend:  PYTHONPATH=. .venv/bin/python scripts/check_care_llm_provider.py
"""
import time

from app.config import settings
from app.services.care_llm_client import get_care_llm


def line(c="-"):
    print(c * 72)


def main() -> int:
    provider = (settings.care_llm_provider or "local").lower()
    print("Care LLM backend check")
    line("=")
    print(f"  enabled  : {settings.care_llm_enabled}")
    print(f"  provider : {provider}")
    print(f"  model    : {settings.care_llm_model}")
    if provider == "openai":
        key = settings.care_llm_api_key
        print(f"  base_url : {settings.care_llm_base_url or '(unset)'}")
        print(f"  api_key  : {'set, ' + str(len(key)) + ' chars' if key else 'MISSING'}")
    line()

    if not settings.care_llm_enabled:
        print("FAIL: CARE_LLM_ENABLED is false — care serves deterministic replies only.")
        return 1

    # Config mistakes that produce a silent permanent fallback, caught before any network
    # call so the error names the cause instead of surfacing as a timeout.
    if provider == "openai":
        if not settings.care_llm_base_url:
            print("FAIL: CARE_LLM_BASE_URL is empty.")
            return 1
        if settings.care_llm_model.endswith(".gguf"):
            print("FAIL: CARE_LLM_MODEL is a local GGUF filename, not a hosted model id.")
            print("      Expected something like mistralai/Mistral-7B-Instruct-v0.2")
            return 1

    client = get_care_llm()
    if client is None:
        print("FAIL: get_care_llm() returned None.")
        return 1
    print(f"  client   : {type(client).__name__}")
    line()

    # 1) Warmup — for the hosted path this is the TLS handshake plus a token, and it also
    #    proves the key is accepted. A failure here is almost always auth or a wrong model id.
    t0 = time.time()
    client.warmup()
    print(f"[1] warmup               {time.time() - t0:6.2f}s")

    if not client.available():
        print("FAIL: client reports unavailable.")
        return 1

    # 2) A realistic care turn, twice. The second call reuses the pooled connection, so the
    #    gap between them is the per-turn handshake cost that pooling removes.
    messages = [
        {"role": "system", "content": "You are a bank's customer care assistant. "
                                      "Answer in one or two short sentences."},
        {"role": "user", "content": "Hi, I think someone used my card without my permission. "
                                    "What should I do?"},
    ]
    text = ""
    for i in (1, 2):
        t0 = time.time()
        result = client.generate_chat(messages, max_tokens=88)
        elapsed = time.time() - t0
        if result is None:
            print(f"[2] generate_chat #{i}     FAILED (see care_llm_generate_failed in logs)")
            return 1
        text = result.text
        print(f"[2] generate_chat #{i}    {elapsed:6.2f}s  "
              f"{result.tokens:3d} tok  ({result.tokens / max(elapsed, 0.01):.1f} tok/s)")
    print(f"    reply: {text[:200]}")
    line()

    # 3) Streaming — time-to-first-token is what the customer experiences as "it responded".
    t0 = time.time()
    ttft = None
    chunks = 0
    streamed = ""
    for piece in client.stream_chat(messages, max_tokens=88):
        if ttft is None:
            ttft = time.time() - t0
        chunks += 1
        streamed += piece
    total = time.time() - t0
    if ttft is None:
        print("[3] stream_chat          FAILED (no chunks — streaming unsupported or errored)")
        return 1
    print(f"[3] stream_chat          first token {ttft:5.2f}s   full {total:5.2f}s  "
          f"({chunks} chunks)")
    print(f"    reply: {streamed[:200]}")
    line("=")
    print("PASS — care LLM is answering from "
          f"{settings.care_llm_base_url if provider == 'openai' else 'the local GGUF'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
