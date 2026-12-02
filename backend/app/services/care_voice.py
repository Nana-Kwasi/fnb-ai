"""Speech in and out for the care assistant, served by DeepInfra.

Voice is a transport around the care engine, never a second engine. A spoken turn is:

    audio -> transcribe() -> /care/chat/stream (unchanged) -> speakable_text() -> synthesize()

so every gate the chat path enforces (card consent, the emergency flow, grounding, never
deciding a loan) applies to a spoken request exactly as to a typed one. A speech-to-speech
model would answer on its own and walk straight past all of them.

Both calls go to the same OpenAI-compatible endpoint and key as the care LLM. Failures raise
``VoiceUnavailable``; the router turns that into a 503 the client shows as "voice is
unavailable, type instead", because the typed path is still working.
"""
from __future__ import annotations

import asyncio
import base64
import io
import re
import wave

import httpx

from app.config import settings
from app.observability import get_logger

_logger = get_logger(__name__)

_client: httpx.AsyncClient | None = None


class VoiceUnavailable(RuntimeError):
    pass


def available() -> bool:
    return bool(
        settings.care_voice_enabled
        and settings.care_llm_base_url
        and settings.care_llm_api_key
    )


def _http() -> httpx.AsyncClient:
    """One client, kept: a TLS handshake per sentence would cost about what the synthesis does."""
    global _client
    if _client is None:
        _client = httpx.AsyncClient(
            base_url=settings.care_llm_base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {settings.care_llm_api_key}"},
            timeout=httpx.Timeout(settings.care_voice_timeout_seconds, connect=5.0),
        )
    return _client


async def transcribe(audio: bytes, *, filename: str, content_type: str | None,
                     language: str | None = None) -> str:
    """Audio clip -> text. Empty string when nothing intelligible was said."""
    return (await transcribe_detailed(audio, filename=filename, content_type=content_type,
                                      language=language))["text"]


async def transcribe_detailed(audio: bytes, *, filename: str, content_type: str | None,
                              language: str | None = None) -> dict:
    """Audio clip -> {"text", "confidence"}.

    `confidence` is Whisper's lowest per-segment average log-probability (about -0.2 for clear
    speech, below -1 for a guess), or None when the model gives none. The app uses it to tell a
    clear "Hi." from a garbled hesitation before deciding whether the customer has finished.
    """
    if not available():
        raise VoiceUnavailable("voice is not configured")
    is_wav = filename.lower().endswith(".wav") or (content_type or "").endswith("wav")
    primary = settings.care_voice_stt_model if is_wav else settings.care_voice_stt_fallback_model
    models = [primary]
    if settings.care_voice_stt_fallback_model not in models:
        models.append(settings.care_voice_stt_fallback_model)

    last_error: Exception | None = None
    for model in models:
        try:
            body = await _transcribe_with(model, audio, filename, content_type, language)
        except (httpx.HTTPError, ValueError) as exc:
            # The transcript is the customer's words, so it is never logged; the failure is.
            _logger.warning("care_voice_stt_failed", model=model, error=type(exc).__name__)
            last_error = exc
            continue
        # Judged against the seconds that actually contain a voice, when that can be measured:
        # Whisper put "Thank you." into a 10s clip that held under a second of sound, and it went
        # to the bank as the customer's words.
        speech = _speech_seconds(audio)
        text = _plausible_for_duration(_confident_text(body), speech or body.get("duration"))
        _keep_for_diagnosis(audio, filename, {**body, "_model": model}, text)
        # Only the segments that were kept. Counting a discarded junk segment (":- :-" at -2.3)
        # made a clear "Hii!" look like a garbled guess, and it was treated as hesitation.
        segs = body.get("segments") or []
        looping = _stock_loop(segs)
        probs = [seg.get("avg_logprob") for seg in segs
                 if isinstance(seg.get("avg_logprob"), (int, float))
                 and _segment_kept(seg) and not (looping and _is_stock(_seg_text(seg)))]
        return {"text": text, "confidence": round(min(probs), 3) if probs and text else None}
    raise VoiceUnavailable("transcription failed") from last_error


async def _transcribe_with(model: str, audio: bytes, filename: str, content_type: str | None,
                           language: str | None) -> dict:
    # verbose_json carries per-segment confidence (Whisper), which is what tells words from noise.
    data = {
        "model": model,
        "response_format": "verbose_json",
        # No `prompt`. A banking vocabulary prompt was tried and removed (2026-10-09): on the
        # customer's own clips it made short words fail — "Hi" came back as "" and as
        # ":- :-  Hii!", "Home loan" as "" — while longer sentences came out the same either way.
    }
    if language:
        data["language"] = language
    # One retry on a failed connection. On a mobile hotspot the link drops for a second or two
    # at a time; without this each drop surfaced to the customer as "I didn't catch that".
    for attempt in (1, 2):
        try:
            resp = await _http().post(
                "/audio/transcriptions",
                data=data,
                files={"file": (filename, audio, content_type or "application/octet-stream")},
            )
            break
        except (httpx.ConnectError, httpx.ConnectTimeout):
            if attempt == 2:
                raise
            await asyncio.sleep(0.4)
    resp.raise_for_status()
    return resp.json()


# Whisper writes *something* for almost any audio. Given traffic, a fan or a distant TV it will
# produce a fluent sentence — the first device test got "I'm going to go to the next one." from
# a room nobody was speaking in, and the assistant answered it. Each segment carries the model's
# own doubt, and a segment it thinks is probably not speech is dropped.
#
# Confidence (avg log-prob) is only a backstop, set low on purpose. The first cut-off, -0.8, was
# tuned on a synthetic voice and threw away the customer's real, correctly heard "What's my
# balance?" twice (-0.90 and -0.81 on the device). Real speech through the phone's voice
# processing lands around -0.4 to -1.0; the stock-phrase rule below catches the classic
# hallucinations instead.
NO_SPEECH_MAX = 0.5
AVG_LOGPROB_MIN = -1.4
COMPRESSION_MAX = 2.4   # higher = repetition loops, a classic hallucination


# People speak at roughly 2-4 words a second; 7 is beyond a fast talker. Text longer than the
# clip could hold was not heard, it was generated — the Voxtral failure wrote 60 words into a
# 2.2s clip. Whatever the model, such a transcript is refused rather than sent as the customer's.
MAX_WORDS_PER_SECOND = 7.0


def _speech_seconds(audio: bytes) -> float | None:
    """Seconds of a 16-bit WAV louder than -35 dBFS (50 ms frames), or None if not a WAV."""
    try:
        import numpy as np

        with wave.open(io.BytesIO(audio)) as w:
            if w.getsampwidth() != 2:
                return None
            rate = w.getframerate()
            x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32)
            if w.getnchannels() > 1:
                x = x.reshape(-1, w.getnchannels()).mean(axis=1)
    except (wave.Error, EOFError, ValueError):
        return None
    hop = max(1, rate // 20)
    n = len(x) // hop
    if n == 0:
        return 0.0
    frames = (x[: n * hop] / 32768.0).reshape(n, hop)
    db = 20 * np.log10(np.sqrt((frames ** 2).mean(axis=1)) + 1e-9)
    return float((db > -35).sum()) * hop / rate


def _plausible_for_duration(text: str, duration) -> str:
    try:
        seconds = float(duration or 0)
    except (TypeError, ValueError):
        return text
    if seconds > 0 and len(text.split()) > max(4, seconds * MAX_WORDS_PER_SECOND):
        _logger.warning("care_voice_stt_implausible", words=len(text.split()), seconds=seconds)
        return ""
    return text


def _keep_for_diagnosis(audio: bytes, filename: str, body: dict, kept: str) -> None:
    folder = settings.care_voice_debug_dir
    if not folder:
        return
    import json
    import os
    import time

    try:
        os.makedirs(folder, exist_ok=True)
        stem = os.path.join(folder, time.strftime("%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}")
        ext = os.path.splitext(filename)[1] or ".m4a"
        with open(stem + ext, "wb") as fh:
            fh.write(audio)
        with open(stem + ".json", "w") as fh:
            json.dump({"kept": kept, "whisper": body}, fh, indent=1)
    except OSError:
        pass


def _seg_text(seg: dict) -> str:
    return _SOUND_TAG.sub("", seg.get("text") or "").strip(" -.,:;")


def _stock_loop(segments: list) -> bool:
    """A stock phrase in two or more segments of one clip is Whisper looping, not a person.

    The phantom "Thank you." that reached the bank as the customer's words came from a clip
    whose segments read "I / Thank you. / Thank you. / Thank you. / Thank you." — one of them
    scored a confident -0.29, so the confidence rule alone let it through. Someone who means
    it says it once.
    """
    return sum(1 for seg in segments if _is_stock(_seg_text(seg))) >= 2


def _segment_kept(seg: dict) -> bool:
    seg_text = _seg_text(seg)
    if not re.search(r"[A-Za-z0-9]", seg_text):
        return False
    if (seg.get("no_speech_prob") or 0) > NO_SPEECH_MAX:
        return False
    if (seg.get("avg_logprob") or 0) < AVG_LOGPROB_MIN:
        return False
    if (seg.get("compression_ratio") or 0) > COMPRESSION_MAX:
        return False
    return not (_is_stock(seg_text) and (
        (seg.get("avg_logprob") or 0) < -0.45 or (seg.get("no_speech_prob") or 0) > 0.2))


def _confident_text(body: dict) -> str:
    segments = body.get("segments")
    if not isinstance(segments, list):
        # No per-segment confidence (Voxtral). It marks non-speech as "." rather than inventing
        # a phrase, so the test is simply whether any words came back.
        text = _tidy(_SOUND_TAG.sub("", body.get("text") or ""))
        return text if re.search(r"[A-Za-z0-9]", text) else ""
    looping = _stock_loop(segments)
    kept = []
    for seg in segments:
        seg_text = _SOUND_TAG.sub("", seg.get("text") or "").strip(" -.,")
        if looping and _is_stock(seg_text):
            continue
        # A stock phrase as a whole segment is the classic hallucination: trust it only when
        # the model was sure. A real "Thank you" is clear; noise turned into one is not.
        if _is_stock(seg_text) and (
            (seg.get("avg_logprob") or 0) < -0.45 or (seg.get("no_speech_prob") or 0) > 0.2
        ):
            continue
        if (seg.get("no_speech_prob") or 0) > NO_SPEECH_MAX:
            continue
        if (seg.get("avg_logprob") or 0) < AVG_LOGPROB_MIN:
            continue
        if (seg.get("compression_ratio") or 0) > COMPRESSION_MAX:
            continue
        kept.append(_SOUND_TAG.sub("", seg.get("text") or "").strip())
    return _tidy(" ".join(t for t in kept if t))


def _is_stock(text: str) -> bool:
    return re.sub(r"[^a-z' ]", "", text.lower()).strip() in _SILENCE_PHRASES


# Whisper's repetition loop: "Wednesday, Wednesday, Wednesday, Wednesday," for one "Wednesday".
# A word said three or more times running is collapsed to one; nobody says it that way on purpose.
_REPEATS = re.compile(r"\b(\w+)(?:[\s,.]+\1\b){2,}[,.]?", re.IGNORECASE)


def _tidy(text: str) -> str:
    # Leading dashes and dots come from dropped segments and caption formatting: ".  hi".
    out = re.sub(r"\s{2,}", " ", text).strip()
    out = _REPEATS.sub(r"\1", out)
    return re.sub(r"^[\s\-.,]+", "", out)


# Whisper fills silence with stock phrases learnt from subtitled video. Sent on to the care
# engine, "Thank you." on a silent clip would be answered as if the customer had said it.
_SILENCE_PHRASES = {
    "", "you", "thank you", "thanks for watching", "thank you for watching", "bye",
    "subtitles by the amara.org community", "please subscribe", "i'm sorry", "im sorry",
    "thank you bye", "bye bye", "okay", "hmm",
}
# Sound captions Whisper learnt from subtitles: *Loud noise*, [Music], (laughs).
_SOUND_TAG = re.compile(r"\*[^*]{1,40}\*|\[[^\]]{1,40}\]|\([^)]{1,40}\)")


async def synthesize(text: str) -> tuple[str, str]:
    """Text -> (base64 mp3, mime type).

    Base64 in JSON rather than raw bytes because the app has to write the clip to a file
    before it can play it, and React Native's fetch has no reliable binary body on every
    platform. A sentence of mp3 is ~30 KB, so the encoding overhead is noise.
    """
    if not available():
        raise VoiceUnavailable("voice is not configured")
    try:
        resp = await _http().post(
            "/audio/speech",
            json={
                "model": settings.care_voice_tts_model,
                "input": text,
                "voice": settings.care_voice_tts_voice,
                "response_format": "mp3",
            },
        )
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        _logger.warning("care_voice_tts_failed", error=type(exc).__name__)
        raise VoiceUnavailable("synthesis failed") from exc
    return base64.b64encode(resp.content).decode("ascii"), "audio/mpeg"


async def synthesize_timed(display_text: str) -> dict:
    """The words on screen -> their audio, plus when each part of them is said.

    Returns {"audio_base64", "mime_type", "spoken_text", "marks"}. `marks` is a list of
    [character offset in display_text, seconds into the clip]: by that moment, the text up to
    that offset has been spoken. The app reveals the chat at exactly that pace.

    Uses DeepInfra's native Kokoro endpoint, which reports when each word starts and ends.
    Spreading a sentence's text evenly over its clip drifted: speech is not even, and the
    spoken words differ from the screen ("15.6 km", "2,000.00 GHS" said as words, a map
    position on screen and skipped aloud). The model itself runs in ~80 ms; the rest is network.
    """
    if not available():
        raise VoiceUnavailable("voice is not configured")
    spoken = speakable_text(display_text)[: settings.care_voice_max_tts_chars]
    if not spoken:
        raise ValueError("nothing to say")
    url = settings.care_llm_base_url.rstrip("/").replace("/v1/openai", "/v1/inference")
    try:
        resp = await _http().post(
            f"{url}/{settings.care_voice_tts_model}",
            json={
                "text": spoken,
                "preset_voice": [settings.care_voice_tts_voice],
                "output_format": "mp3",
                "return_timestamps": True,
            },
        )
        resp.raise_for_status()
        body = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        _logger.warning("care_voice_tts_failed", error=type(exc).__name__)
        raise VoiceUnavailable("synthesis failed") from exc
    audio = str(body.get("audio") or "")
    if audio.startswith("data:"):
        audio = audio.split(",", 1)[1]
    if not audio:
        raise VoiceUnavailable("synthesis returned no audio")
    return {
        "audio_base64": audio,
        "mime_type": "audio/mpeg",
        "spoken_text": spoken,
        "marks": align_marks(display_text, body.get("words") or []),
    }


_TOKEN = re.compile(r"[A-Za-z0-9']+")


def align_marks(display_text: str, words: list) -> list[list[float]]:
    """Map spoken word timings onto character offsets of the text on screen.

    Words that appear in both (most of them) become anchors: "the screen text up to the end
    of this word" is reached at "the moment the voice finishes it". Between anchors — a number
    said as words, a skipped map position — the app interpolates. Always starts at [0, first
    word start] and ends at [len(text), last word end].
    """
    import difflib

    shown = [(m.group(0).lower(), m.end()) for m in _TOKEN.finditer(display_text)]
    said = []
    for w in words:
        for tok in _TOKEN.findall(str(w.get("text") or "")):
            said.append((tok.lower(), float(w.get("start") or 0), float(w.get("end") or 0)))
    if not said:
        return [[0, 0.0], [len(display_text), 0.0]]

    marks = [[0, said[0][1]]]
    matcher = difflib.SequenceMatcher(a=[t for t, _ in shown], b=[t for t, _, _ in said],
                                      autojunk=False)
    for block in matcher.get_matching_blocks():
        for k in range(block.size):
            offset = shown[block.a + k][1]
            at = said[block.b + k][2]
            if offset > marks[-1][0] and at >= marks[-1][1]:
                marks.append([offset, round(at, 3)])
    end = round(said[-1][2], 3)
    if marks[-1][0] < len(display_text):
        marks.append([len(display_text), max(end, marks[-1][1])])
    return marks


# ── Turning a chat reply into something that sounds right ───────────────────────────────────
#
# Replies are written to be read: markdown, masked card numbers, currency codes, links. Read
# aloud verbatim they become "asterisk asterisk", "G H S" and a URL spelt out letter by letter.

_URL = re.compile(r"https?://\S+")
_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_MASKED_CARD = re.compile(r"(?:[*•xX]{2,}[\s-]?)+(\d{4})\b")
_MD_MARKS = re.compile(r"[*_`#>]+")
_BULLET = re.compile(r"^\s*(?:[-•*]|\d+[.)])\s+", re.MULTILINE)
_EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿️]")


# ── Saying numbers ─────────────────────────────────────────────────────────────────────────
#
# Handed "2,000.00 GHS" the voice read every character — "two comma zero zero zero point zero
# zero G H S". Amounts are turned into words before synthesis: "two thousand cedis".

_ONES = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
         "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen",
         "eighteen", "nineteen"]
_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
_SCALES = [(10**12, "trillion"), (10**9, "billion"), (10**6, "million"), (1000, "thousand")]


def number_words(n: int) -> str:
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10] + ("" if n % 10 == 0 else "-" + _ONES[n % 10])
    if n < 1000:
        rest = n % 100
        return _ONES[n // 100] + " hundred" + ("" if rest == 0 else " and " + number_words(rest))
    for size, name in _SCALES:
        if n >= size:
            head, rest = divmod(n, size)
            tail = "" if rest == 0 else (" and " if rest < 100 else " ") + number_words(rest)
            return f"{number_words(head)} {name}{tail}"
    return str(n)


def _money_words(amount: str, unit: str = "cedi", minor: str = "pesewas") -> str:
    whole, _, frac = amount.replace(",", "").partition(".")
    major = int(whole or 0)
    cents = int((frac + "00")[:2]) if frac else 0
    out = f"{number_words(major)} {unit if major == 1 else unit + 's'}"
    if cents:
        out += f" and {number_words(cents)} {minor}"
    return out


_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_CUR = r"(?:GHS|GH₵|GH¢|₵|cedis?)"
# "50,000–2,000,000 GHS" / "50,000 to 2,000,000 GHS"
_MONEY_RANGE = re.compile(rf"({_NUM})\s*(?:–|-|to)\s*({_NUM})\s*{_CUR}")
_MONEY_AFTER = re.compile(rf"({_NUM})\s*{_CUR}\b")
_MONEY_BEFORE = re.compile(rf"{_CUR}\s?({_NUM})")
_USD_AFTER = re.compile(rf"({_NUM})\s*(?:USD|US\$)")
_USD_BEFORE = re.compile(rf"(?:USD|US\$|\$)\s?({_NUM})")
# Any other digit-grouped number ("299 transactions" is fine as it is; "100,000" is not).
_GROUPED = re.compile(r"\b\d{1,3}(?:,\d{3})+\b")
_PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s?%")
# A map position is for the screen, not for reading aloud.
_COORDS = re.compile(r"[^\n.]*\d+\.\d+°\s?[NS][^\n]*")


# "acc-06704577" read aloud is eleven characters of noise; people say the last four.
_ACCOUNT_REF = re.compile(r"\b(?:on )?account acc-\d*(\d{4})\b|\bacc-\d*(\d{4})\b")


def _say_numbers(text: str) -> str:
    out = _COORDS.sub("", text)
    out = _ACCOUNT_REF.sub(lambda m: f"your account ending {' '.join(m.group(1) or m.group(2))}", out)
    out = _MONEY_RANGE.sub(
        lambda m: f"{_money_words(m.group(1)).rsplit(' ', 1)[0]} to {_money_words(m.group(2))}", out)
    out = _MONEY_AFTER.sub(lambda m: _money_words(m.group(1)), out)
    out = _MONEY_BEFORE.sub(lambda m: _money_words(m.group(1)), out)
    out = _USD_AFTER.sub(lambda m: _money_words(m.group(1), "dollar", "cents"), out)
    out = _USD_BEFORE.sub(lambda m: _money_words(m.group(1), "dollar", "cents"), out)
    out = _GROUPED.sub(lambda m: number_words(int(m.group(0).replace(",", ""))), out)
    out = re.sub(r"(\d)\s?km\b", r"\1 kilometres", out)
    out = re.sub(r"(\d)\s?min\b", r"\1 minutes", out)
    return _PERCENT.sub(r"\1 percent", out)


# Things written for the eye. Read aloud they are what makes it sound like a document being
# recited rather than a person talking: reference codes, arrows, dot separators.
_REF_LINE = re.compile(r"[^\n]*\b(?:transaction id|reference|ref)\b\s*:?\s*[a-z0-9-]{6,}[^\n]*", re.I)
_REF_CODE = re.compile(r"\(?\b(?:transaction id\s*)?cb-tr-[a-z0-9]+\)?", re.I)


def _conversational(text: str) -> str:
    out = _REF_LINE.sub("", text)
    out = _REF_CODE.sub("", out)
    out = re.sub(r"\s*←\s*(\w+)", r", the \1", out)   # "15.6 km ← closest" -> ", the closest"
    out = re.sub(r"\s+[·•|]\s+", ", ", out)            # "open 24 hours · cash deposit"
    out = re.sub(r"\s+[—–]\s+", ", ", out)             # "Achimota Mall ATM — 15.6 km"
    out = re.sub(r"⚠️?|✅|❌|📍|👉", "", out)
    return out


def speakable_text(text: str) -> str:
    out = _conversational(text or "")
    out = _MD_LINK.sub(r"\1", out)
    out = _URL.sub("the link in the chat", out)
    out = _MASKED_CARD.sub(r"ending \1", out)
    out = _say_numbers(out)
    out = _BULLET.sub("", out)
    out = _MD_MARKS.sub("", out)
    out = _EMOJI.sub("", out)
    # A list item has no full stop; joined with a bare space the voice runs them together.
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    out = " ".join(ln if ln[-1] in ".!?:;," else ln + "." for ln in lines)
    return re.sub(r"\s{2,}", " ", out).strip()
