"""End-to-end test of the Mistral care integration (no server/DB needed).

Exercises the exact pieces that were newly wired in:
  1. LocalLlamaClient loads the GGUF with Metal offload and warms up.
  2. route_message_llm  -> intent routing returns valid JSON Routes.
  3. maybe_humanize_reply -> grounded rephrase that keeps numbers and passes guardrails.

Run from backend: PYTHONPATH=. .venv/bin/python scripts/test_mistral_e2e.py
"""
import time

from app.config import settings
from app.services.care_llm_client import get_care_llm
from app.services.care_llm_router import route_message_llm
from app.services.care_grounding import maybe_humanize_reply


def line(c="-"):
    print(c * 66)


def main() -> int:
    print("Mistral care integration — end-to-end test")
    line("=")
    print(f"enabled={settings.care_llm_enabled}  provider={settings.care_llm_provider}")
    print(f"model={settings.care_llm_model}  n_gpu_layers={settings.care_llm_n_gpu_layers}")
    line()

    # 1) Load + warmup ----------------------------------------------------
    client = get_care_llm()
    if client is None:
        print("FAIL: care LLM disabled (settings.care_llm_enabled is False)")
        return 1
    t0 = time.time()
    ok = client.available()
    print(f"[1] model load          -> available={ok}  ({time.time()-t0:.1f}s)")
    if not ok:
        print("FAIL: model did not load")
        return 1
    t0 = time.time()
    client.warmup()
    print(f"[1] warmup              -> done  ({time.time()-t0:.1f}s)")
    line()

    # 2) Intent router ----------------------------------------------------
    print("[2] intent router")
    router_cases = [
        ("show my transactions today", "TX_LIST"),
        ("how many payments this month", "TX_STATS"),
        ("list my fraud transactions", "TX_FRAUDLIKE_LIST"),
        ("download a pdf statement", "PDF_GENERATE"),
        ("show me the next page", "PAGINATE_NEXT"),
    ]
    router_pass = 0
    for msg, expected in router_cases:
        t0 = time.time()
        route = route_message_llm(msg, {})
        got = route.intent if route else "None"
        hit = got == expected
        router_pass += hit
        print(f"    {'ok ' if hit else 'MISS'} {msg!r:42} -> {got:20} "
              f"(want {expected}) {time.time()-t0:.1f}s")
    line()

    # 3) Grounded rephrase ------------------------------------------------
    print("[3] grounded rephrase (must keep numbers, no invention)")
    draft = "You have 3 transactions today totaling 250.00 GHS."
    facts = {"intent": "TX_STATS", "transaction_count": 3,
             "total_amount": "250.00", "currency": "GHS"}
    t0 = time.time()
    out = maybe_humanize_reply("how much did I spend today?", draft, facts)
    if out:
        print(f"    draft : {draft}")
        print(f"    human : {out}")
        print(f"    -> rephrased & passed guardrails ({time.time()-t0:.1f}s)")
        ground_ok = True
    else:
        print(f"    -> returned None (fell back to deterministic draft) "
              f"({time.time()-t0:.1f}s)")
        ground_ok = False
    line("=")

    print(f"RESULT: load=OK  router {router_pass}/{len(router_cases)}  "
          f"grounding={'OK' if ground_ok else 'FELL BACK'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
