"""Provider-agnostic client for the care LLM (Mistral).

The care engine must not care *where* the model runs. The model may be a local GGUF served
through llama.cpp with Metal GPU offload, or a hosted OpenAI-compatible endpoint (DeepInfra,
vLLM, Together, Groq) running the same Mistral weights on a datacentre GPU. Both are reached
through the same ``generate_chat`` call, selected by ``settings.care_llm_provider``. Switching
hosts is therefore a configuration change, not a code change.

Design rules:
  * One shared instance (``get_care_llm``); the local backend loads ~4.4GB of weights,
    so it is created once and kept warm, never per request.
  * Failures degrade, never raise: ``generate_chat`` returns ``None`` on any error or
    timeout so the caller falls back to the deterministic engine. In banking, a missing
    LLM must never take the care endpoint down.
  * Mistral instruction format is applied by the local backend; OpenAI-compatible
    servers apply their own chat template, so we pass role-tagged messages there.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Iterator, Optional

from app.config import settings
from app.observability import get_logger

_logger = get_logger(__name__)

Message = dict  # {"role": "system"|"user"|"assistant", "content": str}


@dataclass
class LlmResult:
    text: str
    tokens: int
    latency_ms: int
    provider: str


class CareLLMClient:
    """Base interface. Subclasses implement one serving backend."""

    provider = "base"

    def generate_chat(self, messages: list[Message], *, max_tokens: int | None = None,
                      temperature: float | None = None) -> Optional[LlmResult]:
        raise NotImplementedError

    def stream_chat(self, messages: list[Message], *, max_tokens: int | None = None,
                    temperature: float | None = None) -> Iterator[str]:
        """Yield generated text incrementally.

        Exists so a slow reply can reach the customer as it is written instead of after it
        is finished: on a laptop GPU a conversational turn takes 7–14s, and a customer
        watching a spinner for that long assumes the assistant is broken. Same guarantee as
        ``generate_chat`` — on any failure it yields nothing rather than raising, so the
        caller can fall back to the deterministic reply.

        Default implementation degrades to one chunk, so a backend that cannot stream still
        works through the streaming code path.
        """
        result = self.generate_chat(messages, max_tokens=max_tokens, temperature=temperature)
        if result is not None and result.text:
            yield result.text

    def warmup(self) -> None:
        """Optionally trigger backend init / shader compile so the first real request is fast."""

    def available(self) -> bool:
        return True


class LocalLlamaClient(CareLLMClient):
    """llama.cpp GGUF backend. GPU offload via n_gpu_layers (-1 = all layers)."""

    provider = "local"

    def __init__(self) -> None:
        self._llm = None
        self._lock = threading.Lock()
        self._load_error: str | None = None

    def _resolve_model_path(self) -> Optional[str]:
        # Reuse the existing resolver so the file is found under models/llm/<name> both
        # in the repo tree and in a container.
        from app.model_paths import resolve_llama_gguf_path

        p = resolve_llama_gguf_path(settings.care_llm_model) or resolve_llama_gguf_path(
            f"/models/{settings.care_llm_model}"
        )
        return str(p) if p else None

    def _ensure_loaded(self):
        if self._llm is not None or self._load_error is not None:
            return self._llm
        with self._lock:
            if self._llm is not None or self._load_error is not None:
                return self._llm
            try:
                try:
                    from llama_cpp import Llama
                except ImportError as exc:
                    self._load_error = (
                        "CARE_LLM_PROVIDER=local needs llama-cpp-python: install "
                        "requirements-local-llm.txt, or point CARE_LLM_PROVIDER at a hosted "
                        "endpoint."
                    )
                    _logger.error("care_llm_local_dependency_missing", detail=str(exc)[:120])
                    return None

                path = self._resolve_model_path()
                if not path:
                    self._load_error = f"care LLM model not found: {settings.care_llm_model}"
                    _logger.error("care_llm_model_missing", model=settings.care_llm_model)
                    return None
                t0 = time.time()
                self._llm = Llama(
                    model_path=path,
                    n_ctx=settings.care_llm_n_ctx,
                    n_threads=settings.care_llm_n_threads,
                    n_gpu_layers=settings.care_llm_n_gpu_layers,
                    n_batch=512,
                    verbose=False,
                )
                _logger.info(
                    "care_llm_loaded",
                    provider="local",
                    load_s=round(time.time() - t0, 1),
                    n_gpu_layers=settings.care_llm_n_gpu_layers,
                )
            except Exception as exc:  # noqa: BLE001 - degrade, never crash the app
                self._load_error = str(exc)
                _logger.error("care_llm_load_failed", error=str(exc))
                return None
        return self._llm

    @staticmethod
    def _to_mistral_prompt(messages: list[Message]) -> str:
        """Render chat messages in Mistral's [INST] format.

        Mistral v0.2 has no system role; the convention is to prepend the system text to
        the first user turn inside the [INST] block.
        """
        system = "\n".join(m["content"] for m in messages if m["role"] == "system").strip()
        parts: list[str] = []
        first_user = True
        for m in messages:
            if m["role"] == "system":
                continue
            if m["role"] == "user":
                content = m["content"]
                if first_user and system:
                    content = f"{system}\n\n{content}"
                    first_user = False
                parts.append(f"[INST] {content} [/INST]")
            elif m["role"] == "assistant":
                parts.append(f" {m['content']}</s>")
        return "".join(parts)

    def warmup(self) -> None:
        llm = self._ensure_loaded()
        if llm is None:
            return
        try:
            # A representative prompt+generation, not a 1-token ping: Metal compiles
            # shaders lazily per code path, so a realistic length warms prompt-eval and
            # decode together. Without this the first *real* reply paid ~30s; with it the
            # first customer turn is as fast as steady state.
            llm(
                "[INST] You rephrase a bank reply. Rewrite in one sentence: "
                "Transaction TX1 for 10.00 GHS was completed. [/INST]",
                max_tokens=24,
                temperature=0.2,
            )
        except Exception:  # noqa: BLE001
            pass

    def available(self) -> bool:
        return self._ensure_loaded() is not None

    def generate_chat(self, messages, *, max_tokens=None, temperature=None):
        llm = self._ensure_loaded()
        if llm is None:
            return None
        prompt = self._to_mistral_prompt(messages)
        t0 = time.time()
        try:
            out = llm(
                prompt,
                max_tokens=max_tokens or settings.care_llm_max_tokens,
                temperature=settings.care_llm_temperature if temperature is None else temperature,
                stop=["</s>", "[INST]"],
            )
        except Exception as exc:  # noqa: BLE001
            _logger.error("care_llm_generate_failed", provider="local", error=str(exc))
            return None
        choice = (out.get("choices") or [{}])[0]
        return LlmResult(
            text=(choice.get("text") or "").strip(),
            tokens=int((out.get("usage") or {}).get("completion_tokens") or 0),
            latency_ms=int((time.time() - t0) * 1000),
            provider="local",
        )

    def stream_chat(self, messages, *, max_tokens=None, temperature=None):
        llm = self._ensure_loaded()
        if llm is None:
            return
        prompt = self._to_mistral_prompt(messages)
        try:
            # llama.cpp yields OpenAI-shaped completion chunks when stream=True.
            for chunk in llm(
                prompt,
                max_tokens=max_tokens or settings.care_llm_max_tokens,
                temperature=settings.care_llm_temperature if temperature is None else temperature,
                stop=["</s>", "[INST]"],
                stream=True,
            ):
                piece = ((chunk.get("choices") or [{}])[0]).get("text") or ""
                if piece:
                    yield piece
        except Exception as exc:  # noqa: BLE001 - degrade, never crash the endpoint
            _logger.error("care_llm_stream_failed", provider="local", error=str(exc))
            return


class OpenAICompatClient(CareLLMClient):
    """Any OpenAI-compatible /chat/completions endpoint: DeepInfra, vLLM, Together, Groq.

    Written for a *remote* host, which is a different problem from the LAN vLLM this
    originally targeted. Two things follow from the network being the slow part:

      * The HTTP client is created once and kept, so TLS is negotiated once instead of per
        turn. Against a transatlantic host a fresh handshake is 2-3 round trips — several
        hundred milliseconds added to every customer message, for nothing.
      * A hosted endpoint answers 429 (rate limit) and 5xx (capacity) under load where a
        dedicated server would simply have queued. Those are transient by nature, so a
        non-streaming call retries once; the deterministic fallback stays the backstop for
        anything that fails twice.
    """

    provider = "openai"

    # Transient HTTP statuses: the same request is expected to succeed shortly after.
    _RETRY_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504})

    def __init__(self) -> None:
        self._base = settings.care_llm_base_url.rstrip("/")
        self._key = settings.care_llm_api_key
        self._http = None
        self._http_lock = threading.Lock()

        # A GGUF filename is a local-backend model id and means provider was switched to
        # "openai" without switching the model. The endpoint would 404 every call and care
        # would silently serve deterministic replies forever, which looks like "the LLM is
        # off" rather than like a misconfiguration. Say so once, loudly, at construction.
        if settings.care_llm_model.endswith(".gguf"):
            _logger.error(
                "care_llm_model_looks_local",
                model=settings.care_llm_model,
                hint="CARE_LLM_PROVIDER=openai needs a hosted model id, "
                     "e.g. mistralai/Mistral-7B-Instruct-v0.2",
            )

    def _client(self):
        """Shared connection-pooled httpx client (lazy, so import cost is not paid at boot)."""
        if self._http is not None:
            return self._http
        with self._http_lock:
            if self._http is not None:
                return self._http
            import httpx

            self._http = httpx.Client(
                base_url=self._base,
                headers={"Authorization": f"Bearer {self._key}"} if self._key else {},
                # Connect is bounded much tighter than read: reaching the host is fast or
                # broken, while generating 320 tokens legitimately takes many seconds.
                timeout=httpx.Timeout(
                    settings.care_llm_timeout_seconds,
                    connect=settings.care_llm_connect_timeout_seconds,
                ),
                limits=httpx.Limits(max_keepalive_connections=8, max_connections=16),
            )
        return self._http

    def available(self) -> bool:
        return bool(self._base)

    def warmup(self) -> None:
        """Open the TLS connection (and confirm the key works) before the first customer."""
        if not self._base:
            return
        t0 = time.time()
        result = self.generate_chat(
            [{"role": "user", "content": "Say OK."}], max_tokens=4, temperature=0.0
        )
        if result is None:
            _logger.error("care_llm_warmup_failed", provider="openai", base_url=self._base)
            return
        _logger.info(
            "care_llm_loaded",
            provider="openai",
            base_url=self._base,
            model=settings.care_llm_model,
            warmup_ms=int((time.time() - t0) * 1000),
        )

    def _payload(self, messages, max_tokens, temperature, *, stream: bool) -> dict:
        payload = {
            "model": settings.care_llm_model,
            "messages": messages,
            "max_tokens": max_tokens or settings.care_llm_max_tokens,
            "temperature": settings.care_llm_temperature if temperature is None else temperature,
        }
        if stream:
            payload["stream"] = True
        return payload

    def generate_chat(self, messages, *, max_tokens=None, temperature=None):
        if not self._base:
            return None
        import httpx

        payload = self._payload(messages, max_tokens, temperature, stream=False)
        t0 = time.time()
        last_error: str | None = None

        for attempt in range(2):
            try:
                resp = self._client().post("/chat/completions", json=payload)
                if resp.status_code in self._RETRY_STATUS and attempt == 0:
                    last_error = f"HTTP {resp.status_code}"
                    time.sleep(settings.care_llm_retry_backoff_seconds)
                    continue
                resp.raise_for_status()
                data = resp.json()
            except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                last_error = str(exc)
                # Transport errors (connect reset, read timeout mid-flight) are retried on
                # the first attempt only; a status error already passed the retry gate above.
                if attempt == 0 and isinstance(exc, httpx.TransportError):
                    time.sleep(settings.care_llm_retry_backoff_seconds)
                    continue
                break
            except Exception as exc:  # noqa: BLE001 - malformed JSON etc.
                last_error = str(exc)
                break

            choice = (data.get("choices") or [{}])[0]
            text = ((choice.get("message") or {}).get("content") or "").strip()
            return LlmResult(
                text=text,
                tokens=int((data.get("usage") or {}).get("completion_tokens") or 0),
                latency_ms=int((time.time() - t0) * 1000),
                provider="openai",
            )

        _logger.error("care_llm_generate_failed", provider="openai", error=last_error)
        return None

    def stream_chat(self, messages, *, max_tokens=None, temperature=None):
        if not self._base:
            return
        import json as _json

        payload = self._payload(messages, max_tokens, temperature, stream=True)
        try:
            # Not retried: by the time a stream fails the caller may already have released
            # partial text to the customer, and replaying it would duplicate the reply.
            with self._client().stream("POST", "/chat/completions", json=payload) as resp:
                resp.raise_for_status()
                for line in resp.iter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[len("data:") :].strip()
                    if data == "[DONE]":
                        return
                    try:
                        obj = _json.loads(data)
                    except ValueError:
                        continue
                    piece = ((obj.get("choices") or [{}])[0].get("delta") or {}).get("content") or ""
                    if piece:
                        yield piece
        except Exception as exc:  # noqa: BLE001
            _logger.error("care_llm_stream_failed", provider="openai", error=str(exc))
            return


_client: CareLLMClient | None = None
_client_lock = threading.Lock()


def get_care_llm() -> Optional[CareLLMClient]:
    """Return the shared care LLM client, or None when the feature is disabled."""
    global _client
    if not settings.care_llm_enabled:
        return None
    if _client is not None:
        return _client
    with _client_lock:
        if _client is not None:
            return _client
        provider = (settings.care_llm_provider or "local").lower()
        _client = OpenAICompatClient() if provider == "openai" else LocalLlamaClient()
    return _client
