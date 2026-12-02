from datetime import datetime, timezone

import hashlib
import json
import uuid
import os
import time

from fastapi import APIRouter, Depends, Form, HTTPException, Query, UploadFile, File
from fastapi.responses import Response, StreamingResponse
from jose import jwt
from typing import List

from pydantic import BaseModel, Field
from sqlalchemy import select, text as sa_text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import CareUpload, ChatMessage, ChatSession, Customer, TenantBank
from app.models.care_escalation import CareEscalation
from app.models.calibration import CalibrationArtifact
from app.models.model_registry import InferenceTrace, TenantMapper
from app.database import AsyncSessionLocal, get_db
from app.middleware.auth import resolve_tenant
from app.middleware.end_user_auth import resolve_end_user
from app.config import settings
from app.services import handle_chat
from app.services.care_engine import handle_chat_stream, predict_intent_shadow
from app.services.care_escalation import handoff_state
from app.services import agent_identity, care_greeting
from app.services.account_service import fetch_account_profile
from app.services import push_notifications
from app.observability import record_care_request, get_logger as _obs_logger

_logger = _obs_logger(__name__)
from app.services.calibration import apply_calibration
from app.services.mapper_validation import validate_and_dry_run
from app.services.model_routing import resolve_model_route, resolve_shadow_candidate
from app.services.runtime_flags import shadow_scoring_enabled_for
from app.services.care_transactions import (
    STATEMENT_MAX_ROWS,
    customer_transaction_stats,
    list_customer_transactions,
    parse_time_range,
    resolve_customer_or_404,
)
from app.services.care_pdf import (
    StatementRow,
    cached_statement,
    render_statement_pdf,
    statement_cache_key,
    statement_rows_for_content,
)
from app.services.cloudinary_store import upload_bytes, signed_download_url

router = APIRouter()


def _care_trace_payload(route, mapper_validation: dict) -> dict:
    return {
        "route_source": route.source,
        "model_registry_id": route.model_registry_id,
        "mapper_id": route.mapper_id,
        "mapper_validation": mapper_validation,
    }


async def _validate_care_mapper_contract(
    db: AsyncSession,
    *,
    route,
    raw_payload: dict,
) -> tuple[dict | None, dict]:
    if not route.mapper_id:
        return None, {"validated": False, "reason": "no_active_mapper"}
    mapper = await db.get(TenantMapper, route.mapper_id)
    if not mapper:
        raise HTTPException(status_code=422, detail={"code": "mapper_not_configured", "errors": ["Active mapper not found."]})
    canonical, errors = validate_and_dry_run(
        model_type="care",
        contract_version=route.contract_version or mapper.contract_version,
        mapping_json=dict(mapper.mapping_json or {}),
        raw_payload=raw_payload,
    )
    if errors:
        raise HTTPException(status_code=422, detail={"code": "mapper_contract_validation_failed", "errors": errors})
    return canonical, {
        "validated": True,
        "mapper_id": str(mapper.id),
        "mapper_version": mapper.mapper_version,
        "contract_version": route.contract_version or mapper.contract_version,
    }


async def _resolve_active_care_calibration(
    db: AsyncSession,
    *,
    tenant_id,
    model_version: str,
) -> CalibrationArtifact | None:
    return (
        await db.execute(
            select(CalibrationArtifact).where(
                CalibrationArtifact.tenant_id == tenant_id,
                CalibrationArtifact.model_type == "care",
                CalibrationArtifact.model_version == model_version,
                CalibrationArtifact.status == "active",
            )
        )
    ).scalar_one_or_none()


class ChatIn(BaseModel):
    session_id: str
    customer_id: str
    message: str
    channel: str = "mobile_app"
    # Where the customer is, when they have just agreed to share it.
    #
    # Sent per message rather than held on the session, and only on the turn that needs it: a
    # customer who allowed location once to find an ATM has not agreed to be tracked through
    # every conversation afterwards. The client attaches these only when answering a location
    # request, and nothing here stores them.
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    # Voice mode: the customer cut the previous reply off, and this is what they had heard of it.
    # Present (even "") only on the turn right after an interruption. It tells the assistant the
    # customer is probably asking about that reply — "wait, which one?" — and which part of it
    # they missed.
    heard_before_interrupt: str | None = Field(default=None, max_length=4000)


class ChatOut(BaseModel):
    session_id: str
    intent: str
    response: str
    escalate_to_human: bool
    suggested_actions: list[str]
    processing_time_ms: int
    pdf_url: str | None = None
    # Something the *app* must do that the assistant cannot: raise the OS location prompt, and
    # in future anything else that needs a native capability. A structured field rather than a
    # magic string in suggested_actions, because matching on display text breaks the moment the
    # wording is changed or translated.
    client_action: str | None = None
    # Which layer authored the reply the customer sees: "deterministic" (template/rules)
    # or the care LLM model id when it rephrased. humanized=True iff the LLM rephrase was used.
    humanized: bool = False
    model_used: str = "deterministic"
    # "fr" / "pt" when the reply was translated into the customer's language; absent for English.
    language: str | None = None


class CareUploadOut(BaseModel):
    download_url: str
    expires_in_seconds: int
    public_id: str
    resource_type: str
    filename: str
    size_bytes: int


@router.post(
    "/chat",
    response_model=ChatOut,
    summary="Send a customer message and get a reply",
    response_description="The reply, the intent it was understood as, and any suggested actions.",
)
async def chat(
    payload: ChatIn,
    bank: TenantBank = Depends(resolve_tenant),
    db: AsyncSession = Depends(get_db),
    customer_external_id: str = Depends(resolve_end_user),
):
    """
    Answer a banking question from an authenticated customer.

    Send the message; render `response`. `suggested_actions` are the follow-ups worth showing
    as tappable chips, and `escalate_to_human` is set when the conversation should be handed
    to an agent — honour it rather than continuing the bot.

    `intent` tells you what the message was understood as. Two values deserve handling:
    `OUT_OF_SCOPE` means the question was not about banking and the reply says so politely,
    and `HUMAN_ESCALATION` means the customer asked for a person. `unresolved` is true when
    the engine could not map the message to a banking intent at all, which is the signal to
    fall back to your own general assistant if you have one.

    The customer is identified by the end-user token, not by the request body. A
    `customer_id` in the payload must match that token; it is a legacy field and is verified,
    not trusted.

    Statements and uploaded files come back as short-lived signed URLs inside the response —
    open them directly rather than treating them as API endpoints.
    """
    # Backward compatibility: client may still send customer_id, but it must match the token.
    if payload.customer_id != customer_external_id:
        raise HTTPException(status_code=403, detail="Customer mismatch")
    route = await resolve_model_route(
        db,
        tenant_id=bank.id,
        model_type="care",
        strict_mapper=bool(settings.strict_mapper_enforcement),
    )
    _canonical_payload, mapper_validation_meta = await _validate_care_mapper_contract(
        db,
        route=route,
        raw_payload={
            "session_id": payload.session_id,
            "customer_id": customer_external_id,
            "message_text": payload.message,
            "channel": payload.channel,
            "language": None,
            "intent_metadata": None,
            "message_ts": datetime.now(timezone.utc).isoformat(),
        },
    )
    result = await handle_chat(
        db=db,
        bank=bank,
        session_id=payload.session_id,
        customer_id=customer_external_id,
        message=payload.message,
        channel=payload.channel,
        model_artifact_uri=route.artifact_uri,
        latitude=payload.latitude,
        longitude=payload.longitude,
        heard_before_interrupt=payload.heard_before_interrupt,
    )
    await _record_care_turn(
        db,
        bank=bank,
        route=route,
        mapper_validation=mapper_validation_meta,
        result=result,
        message=payload.message,
    )
    return ChatOut(**result)


async def _record_care_turn(
    db: AsyncSession,
    *,
    bank: TenantBank,
    route,
    mapper_validation: dict,
    result: dict,
    message: str,
) -> None:
    """Calibration, shadow scoring, inference trace and metrics for one care turn.

    Shared by the buffered and streaming chat endpoints. A streamed turn is the same
    inference as a buffered one and must appear identically in the trace table and the
    metrics — a model-governance record that depends on which transport the client chose
    would make the audit trail useless.
    """
    calibration = await _resolve_active_care_calibration(db, tenant_id=bank.id, model_version=route.model_version)
    # Care pipeline has no single raw risk score yet; use a stable intent-confidence proxy.
    base_confidence = 0.9 if str(result.get("intent")) not in {"GENERAL_SUPPORT", "UNKNOWN"} else 0.55
    calibrated_confidence = (
        apply_calibration(base_confidence, method=calibration.method, params=dict(calibration.params_json or {}))
        if calibration
        else base_confidence
    )
    shadow_meta = None
    if await shadow_scoring_enabled_for(db, bank.id):
        shadow = await resolve_shadow_candidate(db, tenant_id=bank.id, model_type="care")
        if shadow:
            shadow_intent, shadow_conf = predict_intent_shadow(message, model_artifact_uri=shadow.artifact_uri)
            shadow_cal = await _resolve_active_care_calibration(db, tenant_id=bank.id, model_version=shadow.version)
            shadow_conf_cal = (
                apply_calibration(
                    shadow_conf,
                    method=(shadow_cal.method if shadow_cal else "none"),
                    params=(dict(shadow_cal.params_json or {}) if shadow_cal else {}),
                )
                if shadow_conf is not None
                else None
            )
            shadow_meta = {
                "candidate_model_registry_id": str(shadow.id),
                "candidate_model_version": shadow.version,
                "candidate_intent": shadow_intent,
                "candidate_confidence": shadow_conf,
                "candidate_confidence_calibrated": shadow_conf_cal,
                "candidate_calibration_id": str(shadow_cal.id) if shadow_cal else None,
                "candidate_calibration_method": shadow_cal.method if shadow_cal else "none",
            }
    db.add(
        InferenceTrace(
            tenant_id=bank.id,
            model_type="care",
            model_version=route.model_version,
            mapper_version=route.mapper_version,
            contract_version=route.contract_version,
            decision=result.get("intent"),
            processing_ms=result.get("processing_time_ms"),
            trace_json={
                **_care_trace_payload(route, mapper_validation),
                "confidence_proxy": {
                    "base": base_confidence,
                    "calibrated": calibrated_confidence,
                    "calibration_id": str(calibration.id) if calibration else None,
                    "calibration_method": calibration.method if calibration else "none",
                },
                "shadow": shadow_meta,
            },
        )
    )
    await db.flush()

    # Emit observability metrics
    latency_s = result.get("processing_time_ms", 0) / 1000.0
    escalated = bool(result.get("escalate_to_human", False))
    record_care_request(str(bank.id), result.get("intent", "UNKNOWN"), latency_s, escalated)
    _logger.info(
        "care_chat_processed",
        tenant_id=str(bank.id),
        intent=result.get("intent"),
        escalated=escalated,
        processing_ms=result.get("processing_time_ms"),
    )


def _sse(event: str, data: dict) -> bytes:
    """One Server-Sent Event frame.

    Written by hand rather than pulled from a library because the payload contract is tiny
    and the framing rules matter: the JSON goes on a single ``data:`` line (a raw newline in
    the payload would split the frame and the client would parse half a message), and every
    frame ends with the required blank line.
    """
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n".encode("utf-8")


@router.post(
    "/chat/stream",
    summary="Send a customer message and stream the reply as it is written",
    response_description="A Server-Sent Events stream of the reply.",
)
async def chat_stream(
    payload: ChatIn,
    bank: TenantBank = Depends(resolve_tenant),
    db: AsyncSession = Depends(get_db),
    customer_external_id: str = Depends(resolve_end_user),
):
    """
    The same answer as `POST /care/chat`, delivered as it is produced.

    Use this for a chat UI. `/care/chat` returns nothing until the whole reply exists, which
    on a conversational turn can be several seconds of blank screen; this emits the reply as
    it is written, so it arrives the way a person types.

    The response is a `text/event-stream`. Four event types:

    - `status` — `{"text": "…"}`, something truthful to display while work is in progress.
    - `delta` — `{"text": "…"}`, more reply text. Append these in order and you have the reply.
    - `reset` — discard every `delta` received for this message and start the bubble again.
      Emitted when a partially written reply is withdrawn; the replacement follows as fresh
      `delta` events. Honour it, or the customer keeps text the bank has retracted.
    - `done` — the full response object, identical in shape to `/care/chat`, including
      `intent`, `suggested_actions`, `pdf_url`, `humanized` and `model_used`. Prefer this
      object over your accumulated text for anything other than display.

    Authentication, customer scoping and validation are identical to `/care/chat`: the
    customer comes from the end-user token, and a `customer_id` in the body must match it.
    """
    if payload.customer_id != customer_external_id:
        raise HTTPException(status_code=403, detail="Customer mismatch")

    route = await resolve_model_route(
        db,
        tenant_id=bank.id,
        model_type="care",
        strict_mapper=bool(settings.strict_mapper_enforcement),
    )
    _canonical_payload, mapper_validation_meta = await _validate_care_mapper_contract(
        db,
        route=route,
        raw_payload={
            "session_id": payload.session_id,
            "customer_id": customer_external_id,
            "message_text": payload.message,
            "channel": payload.channel,
            "language": None,
            "intent_metadata": None,
            "message_ts": datetime.now(timezone.utc).isoformat(),
        },
    )

    tenant_id = bank.id
    bank_id_str = str(bank.id)

    async def event_stream():
        # A dedicated session, not the request-scoped one from Depends(get_db). FastAPI exits
        # yield-dependencies before the response body is sent, so a StreamingResponse that
        # used `db` here would be writing through a closed session — and the RLS GUC bound to
        # that connection would be gone with it. This opens its own transaction and binds
        # app.tenant_id itself, exactly as resolve_tenant does for a normal request.
        async with AsyncSessionLocal() as stream_db:
            try:
                await stream_db.execute(
                    sa_text("SELECT set_config('app.tenant_id', :tid, true)"),
                    {"tid": bank_id_str},
                )
                stream_bank = (
                    await stream_db.execute(select(TenantBank).where(TenantBank.id == tenant_id))
                ).scalar_one_or_none()
                if stream_bank is None:
                    yield _sse("error", {"detail": "Tenant not found"})
                    return

                final: dict | None = None
                async for event, data in handle_chat_stream(
                    db=stream_db,
                    bank=stream_bank,
                    session_id=payload.session_id,
                    customer_id=customer_external_id,
                    message=payload.message,
                    channel=payload.channel,
                    model_artifact_uri=route.artifact_uri,
                    latitude=payload.latitude,
                    longitude=payload.longitude,
                    heard_before_interrupt=payload.heard_before_interrupt,
                ):
                    if event == "done":
                        final = data
                        continue
                    yield _sse(event, data)

                if final is not None:
                    await _record_care_turn(
                        stream_db,
                        bank=stream_bank,
                        route=route,
                        mapper_validation=mapper_validation_meta,
                        result=final,
                        message=payload.message,
                    )
                    # Commit before announcing completion. If the write failed, the customer
                    # must see the error rather than a "done" for a turn that was rolled back.
                    await stream_db.commit()
                    yield _sse("done", final)
            except Exception as exc:  # noqa: BLE001
                # The status line is long since sent, so an exception cannot become a 500.
                # Report it in-band and let the client show a failure for this turn.
                await stream_db.rollback()
                _logger.error("care_chat_stream_failed", tenant_id=bank_id_str, error=str(exc))
                yield _sse("error", {"detail": "Something went wrong handling that message."})

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            # Nginx and most reverse proxies buffer responses by default, which would hold
            # the whole stream and deliver it in one lump — defeating the entire point.
            "X-Accel-Buffering": "no",
        },
    )


class VoiceTranscriptOut(BaseModel):
    text: str
    # Lowest per-segment average log-probability (~-0.2 clear, below -1 a guess); None if unknown.
    confidence: float | None = None


class VoiceSpeakIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class VoiceSpeakOut(BaseModel):
    audio_base64: str
    mime_type: str
    spoken_text: str
    # [character offset in the text sent, seconds into the clip]: when each part is said.
    marks: list[list[float]] = []


@router.post("/voice/transcribe", response_model=VoiceTranscriptOut)
async def voice_transcribe(
    audio: UploadFile = File(...),
    language: str | None = Form(default=None),
    bank: TenantBank = Depends(resolve_tenant),
    customer_external_id: str = Depends(resolve_end_user),
):
    """Transcribe one spoken turn. The app then sends the text through `/care/chat/stream`.

    Transcription is a separate call, not folded into the chat stream, so the customer sees
    what was heard before it is acted on, and a spoken "yes" reaches the consent gate through
    the same path as a typed one.
    """
    from app.services import care_voice

    if not care_voice.available():
        raise HTTPException(status_code=503, detail="Voice is not available right now.")
    blob = await audio.read(settings.care_voice_max_upload_bytes + 1)
    if len(blob) > settings.care_voice_max_upload_bytes:
        raise HTTPException(status_code=413, detail="That recording is too long.")
    if not blob:
        return VoiceTranscriptOut(text="", confidence=None)
    try:
        result = await care_voice.transcribe_detailed(
            blob,
            filename=audio.filename or "speech.m4a",
            content_type=audio.content_type,
            language=(language or None),
        )
    except care_voice.VoiceUnavailable:
        raise HTTPException(status_code=503, detail="Voice is not available right now.")
    _logger.info("care_voice_transcribed", tenant_id=str(bank.id), bytes=len(blob),
                 chars=len(result["text"]))
    return VoiceTranscriptOut(**result)


@router.post("/voice/speak", response_model=VoiceSpeakOut)
async def voice_speak(
    payload: VoiceSpeakIn,
    bank: TenantBank = Depends(resolve_tenant),
    customer_external_id: str = Depends(resolve_end_user),
):
    """Synthesise one or two sentences of a reply the app has already received.

    The app asks sentence by sentence as the reply streams in, so the first sentence is
    playing while the rest are still being written and synthesised.
    """
    from app.services import care_voice

    if not care_voice.available():
        raise HTTPException(status_code=503, detail="Voice is not available right now.")
    if not care_voice.speakable_text(payload.text):
        raise HTTPException(status_code=422, detail="Nothing to say.")
    started = time.perf_counter()
    try:
        result = await care_voice.synthesize_timed(payload.text)
    except care_voice.VoiceUnavailable:
        _logger.warning("care_voice_spoke_failed", tenant_id=str(bank.id),
                        ms=int((time.perf_counter() - started) * 1000))
        raise HTTPException(status_code=503, detail="Voice is not available right now.")
    # Timed, because "the voice never came" has been the network every time so far, and the
    # access log only records a request once it finishes.
    _logger.info("care_voice_spoke", tenant_id=str(bank.id), chars=len(payload.text),
                 ms=int((time.perf_counter() - started) * 1000))
    return VoiceSpeakOut(**result)


class MyTxStatsOut(BaseModel):
    range: str
    total_transactions: int
    scored_transactions: int
    fraud_like_transactions: int
    by_decision: dict


@router.get("/my-transactions/stats", response_model=MyTxStatsOut)
async def my_transaction_stats(
    range: str | None = None,
    bank: TenantBank = Depends(resolve_tenant),
    db: AsyncSession = Depends(get_db),
    customer_external_id: str = Depends(resolve_end_user),
):
    customer = await resolve_customer_or_404(db, bank, customer_external_id)
    tz_name = ((bank.tone_config or {}).get("timezone") or "Africa/Accra").strip()
    tr = parse_time_range(time_range_key=range, tz_name=tz_name)
    stats = await customer_transaction_stats(db=db, bank=bank, customer=customer, time_range=tr)
    return MyTxStatsOut(range=(range or "this_week"), **stats)


class MyTxOut(BaseModel):
    range: str
    transactions: list[dict]


@router.get(
    "/my-transactions",
    response_model=MyTxOut,
    summary="List the signed-in customer's recent transactions",
    response_description="Transactions for the authenticated customer, newest first.",
)
async def my_transactions(
    range: str | None = None,
    limit: int = 50,
    decision: str | None = None,
    bank: TenantBank = Depends(resolve_tenant),
    db: AsyncSession = Depends(get_db),
    customer_external_id: str = Depends(resolve_end_user),
):
    """
    The customer's own transaction history, for display in your app.

    Scoped to the customer behind the end-user token — there is no account parameter, so this
    cannot be pointed at somebody else's history. `range` narrows the window (for example
    `this_week`), `decision` filters to a fraud outcome such as `BLOCK`, and `limit` caps the
    result at 50 by default.

    Timestamps are rendered in the tenant's configured timezone rather than UTC, so they match
    what the customer sees elsewhere in your app.
    """
    customer = await resolve_customer_or_404(db, bank, customer_external_id)
    tz_name = ((bank.tone_config or {}).get("timezone") or "Africa/Accra").strip()
    tr = parse_time_range(time_range_key=range, tz_name=tz_name)
    decisions = None
    if decision:
        ds = [d.strip().upper() for d in decision.split(",") if d.strip()]
        decisions = [d for d in ds if d in ("APPROVE", "LIMITED_APPROVAL", "REQUEST_OTP", "BLOCK")] or None
    txs = await list_customer_transactions(
        db=db,
        bank=bank,
        customer=customer,
        time_range=tr,
        limit=limit,
        decision_in=decisions,
    )
    return MyTxOut(range=(range or "this_week"), transactions=txs)


@router.get("/statement.pdf")
async def download_statement_pdf(
    token: str = Query(..., description="Signed download token"),
    db: AsyncSession = Depends(get_db),
):
    """
    Download a PDF statement without headers (token-auth).

    We intentionally allow this endpoint to be opened in a browser/webview. The token is short-lived
    and encodes tenant_id + customer_external_id + range.
    """
    try:
        payload = jwt.decode(
            token,
            settings.care_jwt_secret,
            algorithms=["HS256"],
            audience="bankai-care-pdf",
            issuer="bankai",
            options={"verify_aud": True, "verify_iss": True},
        )
    except Exception as exc:
        raise HTTPException(status_code=401, detail="Invalid token") from exc

    tenant_id = payload.get("tenant_id")
    customer_external_id = payload.get("customer_external_id")
    range_key = payload.get("range") or "this_week"
    content_key = str(payload.get("content") or "all")
    if not tenant_id or not customer_external_id:
        raise HTTPException(status_code=401, detail="Invalid token payload")

    # Resolve bank without API key (token is already bound to tenant_id)
    from sqlalchemy import select, text as sa_text

    bank = (await db.execute(select(TenantBank).where(TenantBank.id == tenant_id))).scalar_one_or_none()
    if bank is None:
        raise HTTPException(status_code=404, detail="Tenant not found")

    # This endpoint authenticates by signed token, not the resolve_tenant dependency, so it
    # must bind the RLS tenant context itself. Without it, the customers/transactions queries
    # below run with no app.tenant_id and row-level security filters everything out — which
    # surfaced as a spurious "Customer not found" on a customer that does exist.
    await db.execute(sa_text("SELECT set_config('app.tenant_id', :tid, true)"), {"tid": str(tenant_id)})

    # The chat turn that handed out this link already rendered the document while it reported
    # progress, so serve those bytes rather than building the same statement twice. A miss — a
    # different worker, or an expired entry — falls through to the full render below.
    cache_key = statement_cache_key(
        str(tenant_id), str(customer_external_id), str(range_key), content_key
    )
    prebuilt = cached_statement(cache_key)
    if prebuilt is not None:
        return Response(
            content=prebuilt,
            media_type="application/pdf",
            headers={
                "Content-Disposition": (
                    f'attachment; filename="statement-{customer_external_id}-{range_key}.pdf"'
                )
            },
        )

    customer = await resolve_customer_or_404(db, bank, str(customer_external_id))
    tz_name = ((bank.tone_config or {}).get("timezone") or "Africa/Accra").strip()
    tr = parse_time_range(time_range_key=str(range_key), tz_name=tz_name)
    stats = await customer_transaction_stats(db=db, bank=bank, customer=customer, time_range=tr)
    # A statement is a document, not a screenful: it must contain every transaction in the
    # period it claims to cover. The old 200-row cap was invisible in the output, so a busy
    # month produced a statement that looked complete and silently omitted rows.
    txs = await list_customer_transactions(
        db=db,
        bank=bank,
        customer=customer,
        time_range=tr,
        limit=STATEMENT_MAX_ROWS,
        max_rows=STATEMENT_MAX_ROWS,
    )

    rows = [
        StatementRow(
            timestamp=datetime.fromisoformat((t.get("timestamp") or "").replace("Z", "+00:00")) if t.get("timestamp") else None,
            transaction_id=str(t.get("transaction_id") or ""),
            amount=float(t.get("amount") or 0.0),
            currency=str(t.get("currency") or ""),
            merchant=t.get("merchant"),
            merchant_category=t.get("merchant_category"),
            decision=t.get("model_decision"),
        )
        for t in txs
    ]
    # Narrow to what was asked for. Done here rather than in the query so the same fetch serves
    # every variant, and so the filter is applied to exactly the rows the full statement would
    # have shown — a filtered statement must never be able to reveal a row the unfiltered one
    # would have omitted.
    rows = statement_rows_for_content(rows, content_key)

    bank_name = (bank.tone_config or {}).get("bank_name") or "BankAI"
    range_label = str(range_key).replace("_", " ")
    if content_key and content_key != "all":
        _content_labels = {
            "fraud": "flagged transactions only",
            "otp": "transactions that needed a one-time code",
            "normal": "approved transactions only",
        }
        range_label = f"{range_label} · {_content_labels.get(content_key, content_key)}"
    pdf_bytes = render_statement_pdf(
        bank_name=str(bank_name),
        customer_external_id=str(customer_external_id),
        range_label=range_label,
        tz_name=tz_name,
        rows=rows,
        stats=stats,
    )
    fn = f"statement-{customer_external_id}-{range_key}.pdf"

    # Optional: store statements in Cloudinary and redirect (better for serverless/webview downloads).
    if bool(getattr(settings, "cloudinary_store_statements", True)):
        res = upload_bytes(
            content=pdf_bytes,
            filename=fn,
            folder=f"statements/{tenant_id}/{customer_external_id}",
            resource_type="raw",
            delivery_type="private",
            tags=["statement", "care_pdf"],
            context={
                "tenant_id": str(tenant_id),
                "customer_external_id": str(customer_external_id),
                "range": str(range_key),
            },
        )
        if res is not None and res.url:
            # Use a short-lived signed URL to avoid public leakage of statements.
            ttl = int(getattr(settings, "care_upload_download_token_ttl_seconds", 300) or 300)
            su = signed_download_url(public_id=res.public_id, resource_type="raw", expires_in_seconds=ttl, filename=fn)
            if su:
                return Response(status_code=302, headers={"Location": su})

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{fn}"'},
    )


@router.get("/uploads/download")
async def care_download_uploaded_file(
    token: str = Query(..., description="Signed download token"),
    db: AsyncSession = Depends(get_db),
):
    """
    Redirect to a short-lived signed Cloudinary URL for an end-user upload.
    """
    try:
        payload = jwt.decode(
            token,
            settings.care_jwt_secret,
            algorithms=["HS256"],
            audience="bankai-care-upload",
            issuer="bankai",
            options={"verify_aud": True, "verify_iss": True},
        )
    except Exception as exc:
        raise HTTPException(status_code=401, detail="Invalid token") from exc

    tenant_id = str(payload.get("tenant_id") or "").strip()
    customer_external_id = str(payload.get("customer_external_id") or "").strip()
    public_id = str(payload.get("public_id") or "").strip()
    resource_type = str(payload.get("resource_type") or "raw").strip()
    filename = str(payload.get("filename") or "download").strip()
    if not tenant_id or not customer_external_id or not public_id:
        raise HTTPException(status_code=401, detail="Invalid token payload")

    # Stored in the database rather than object storage. Re-checked against BOTH the tenant
    # and the customer from the token, never the id alone: the token is signed, but a row id
    # is still an identifier, and one customer must never be able to fetch another's receipt.
    if resource_type == "db":
        try:
            row_id = uuid.UUID(public_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail="File not found") from exc
        await db.execute(
            sa_text("SELECT set_config('app.tenant_id', :tid, true)"), {"tid": tenant_id}
        )
        row = (
            await db.execute(
                select(CareUpload).where(
                    CareUpload.id == row_id,
                    CareUpload.tenant_id == tenant_id,
                    CareUpload.customer_external_id == customer_external_id,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise HTTPException(status_code=404, detail="File not found")
        return Response(
            content=row.content,
            media_type=row.content_type or "application/octet-stream",
            headers={"Content-Disposition": f'attachment; filename="{row.filename}"'},
        )

    ttl = int(getattr(settings, "care_upload_download_token_ttl_seconds", 300) or 300)
    url = signed_download_url(
        public_id=public_id,
        resource_type=resource_type,
        expires_in_seconds=ttl,
        filename=filename,
    )
    if not url:
        raise HTTPException(status_code=503, detail="Download unavailable")
    return Response(status_code=302, headers={"Location": url})


@router.post(
    "/uploads",
    response_model=CareUploadOut,
    summary="Attach a file to a customer conversation",
    response_description="A short-lived signed URL for the stored file.",
)
async def care_upload_to_cloudinary(
    file: UploadFile = File(...),
    session_id: str | None = Form(default=None),
    bank: TenantBank = Depends(resolve_tenant),
    db: AsyncSession = Depends(get_db),
    customer_external_id: str = Depends(resolve_end_user),
):
    """
    Let a customer attach evidence to a support conversation.

    Pass `session_id` — the same one you use for `/care/chat` — and the attachment is recorded
    as a turn in that conversation. Without it the file is stored but no conversation knows it
    exists, which is how this endpoint behaved before: the customer sent a receipt and the
    assistant, and any agent reading the transcript afterwards, had no idea.

    **The assistant cannot read the file.** The care model is text-only, so an attachment is
    evidence for a human — the fraud team or an agent — not something the bot can interpret.
    It will acknowledge that a file arrived and will not pretend to have seen inside it.

    For the cases where a description is not enough — a photo of a disputed receipt, a
    screenshot of a suspicious message, a statement to query. Accepts `.png`, `.jpg`,
    `.jpeg`, `.webp` and `.pdf` within a size cap; anything else is rejected rather than
    stored.

    Returns a short-lived signed URL, not a permanent one. Files are stored per tenant and
    per customer, and the upload is attributed to the customer behind the end-user token —
    a caller cannot file an attachment against somebody else's account.
    """
    if not file.filename:
        raise HTTPException(status_code=400, detail="Missing filename")
    name = str(file.filename)
    lower = name.lower()

    # Keep tight allowlist for end users.
    allowed_ext = (".png", ".jpg", ".jpeg", ".webp", ".pdf")
    if not lower.endswith(allowed_ext):
        raise HTTPException(status_code=400, detail=f"Unsupported file type. Allowed: {', '.join(allowed_ext)}")

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Empty file")

    if not bool(getattr(settings, "care_uploads_enabled", True)):
        raise HTTPException(status_code=403, detail="Uploads disabled")

    max_bytes = int(getattr(settings, "care_upload_max_bytes", 8 * 1024 * 1024) or (8 * 1024 * 1024))
    if len(content) > max_bytes:
        raise HTTPException(status_code=413, detail=f"File too large (max {max_bytes} bytes)")

    # Basic magic-byte validation to reduce spoofing risk (best-effort).
    def _looks_like_pdf(b: bytes) -> bool:
        return b[:5] == b"%PDF-"

    def _looks_like_png(b: bytes) -> bool:
        return b[:8] == b"\x89PNG\r\n\x1a\n"

    def _looks_like_jpeg(b: bytes) -> bool:
        return b[:3] == b"\xff\xd8\xff"

    def _looks_like_webp(b: bytes) -> bool:
        return len(b) > 12 and b[:4] == b"RIFF" and b[8:12] == b"WEBP"

    if lower.endswith(".pdf") and not _looks_like_pdf(content):
        raise HTTPException(status_code=400, detail="File content does not look like a PDF")
    if lower.endswith(".png") and not _looks_like_png(content):
        raise HTTPException(status_code=400, detail="File content does not look like a PNG")
    if lower.endswith((".jpg", ".jpeg")) and not _looks_like_jpeg(content):
        raise HTTPException(status_code=400, detail="File content does not look like a JPEG")
    if lower.endswith(".webp") and not _looks_like_webp(content):
        raise HTTPException(status_code=400, detail="File content does not look like a WEBP")

    # Redis-backed quotas (best-effort; if Redis is down we allow the upload).
    try:
        import redis  # type: ignore

        redis_url = str(getattr(settings, "redis_url", "") or os.getenv("REDIS_URL") or "").strip()
        if redis_url:
            r = redis.Redis.from_url(redis_url, decode_responses=True)
            day = time.strftime("%Y-%m-%d", time.gmtime())
            base = f"care_upload:{str(bank.id)}:{customer_external_id}:{day}"
            files_key = base + ":files"
            bytes_key = base + ":bytes"
            ttl_s = 60 * 60 * 26  # keep a bit longer than 1 day to avoid edge cases

            pipe = r.pipeline()
            pipe.incr(files_key, 1)
            pipe.incrby(bytes_key, len(content))
            pipe.expire(files_key, ttl_s)
            pipe.expire(bytes_key, ttl_s)
            files_used, bytes_used, _t1, _t2 = pipe.execute()

            max_files = int(getattr(settings, "care_upload_max_files_per_day", 20) or 20)
            max_bytes_day = int(getattr(settings, "care_upload_max_bytes_per_day", 40 * 1024 * 1024) or (40 * 1024 * 1024))
            if int(files_used) > max_files or int(bytes_used) > max_bytes_day:
                raise HTTPException(status_code=429, detail="Daily upload quota exceeded")
    except HTTPException:
        raise
    except Exception:
        pass

    # Optional malware scan hook (best-effort). We send metadata + SHA256, not raw file.
    sha = hashlib.sha256(content).hexdigest()
    scan_url = str(getattr(settings, "malware_scan_webhook_url", "") or "").strip()
    if scan_url:
        require_clean = bool(getattr(settings, "malware_scan_require_clean", False))
        timeout_s = float(getattr(settings, "malware_scan_timeout_seconds", 6) or 6)
        try:
            import httpx
            resp = await httpx.AsyncClient(timeout=timeout_s).post(
                scan_url,
                json={
                    "tenant_id": str(bank.id),
                    "customer_external_id": customer_external_id,
                    "filename": name,
                    "size_bytes": len(content),
                    "sha256": sha,
                    "content_type": str(file.content_type or ""),
                },
                headers={"Content-Type": "application/json", "X-Webhook-Event": "MALWARE_SCAN_REQUEST"},
            )
            if require_clean and resp.status_code >= 400:
                raise HTTPException(status_code=503, detail="Malware scan unavailable")
        except HTTPException:
            raise
        except Exception:
            if require_clean:
                raise HTTPException(status_code=503, detail="Malware scan unavailable")

    resource_type = "image" if lower.endswith((".png", ".jpg", ".jpeg", ".webp")) else "raw"
    folder = f"care_uploads/{str(bank.id)}/{customer_external_id}"
    res = upload_bytes(
        content=content,
        filename=name,
        folder=folder,
        resource_type=resource_type,
        delivery_type="private",
        tags=["care_upload", "end_user"],
        context={"tenant_id": str(bank.id), "customer_external_id": customer_external_id, "sha256": sha},
    )
    # Cloudinary is the store when it is configured. Without credentials it returns None, and
    # this endpoint used to answer 503 — so the feature was dead on every machine that lacked
    # production keys. Fall back to the database, which keeps a local restore complete and
    # avoids inventing a second filesystem to secure.
    stored_public_id = res.public_id if res is not None else None
    stored_resource_type = res.resource_type if res is not None else "db"
    if res is None:
        upload_row = CareUpload(
            tenant_id=bank.id,
            customer_external_id=customer_external_id,
            session_id=session_id,
            filename=name,
            content_type=str(file.content_type or ""),
            size_bytes=len(content),
            sha256=sha,
            content=content,
        )
        db.add(upload_row)
        await db.flush()
        stored_public_id = str(upload_row.id)

    # Return a short-lived download token. It redirects to a signed Cloudinary URL, or streams
    # from the database when that is where the file went.
    ttl = int(getattr(settings, "care_upload_download_token_ttl_seconds", 300) or 300)
    now = int(time.time())
    token = jwt.encode(
        {
            "iss": "bankai",
            "aud": "bankai-care-upload",
            "tenant_id": str(bank.id),
            "customer_external_id": customer_external_id,
            "public_id": stored_public_id,
            "resource_type": stored_resource_type,
            "filename": name,
            "iat": now,
            "exp": now + ttl,
        },
        settings.care_jwt_secret,
        algorithm="HS256",
    )
    download_url = "/api/v1/care/uploads/download?token=" + token

    # Record the attachment in the conversation, so the transcript reflects what the customer
    # actually did. Two turns are written: the customer's action, and an acknowledgement that
    # is honest about the limit — the model is text-only and cannot read the file, and an
    # assistant that implied otherwise would have a customer waiting for an answer about a
    # receipt nobody has looked at.
    #
    # Deliberately best-effort: the file is already stored and the customer has their link, so
    # a transcript write that fails must not turn a successful upload into an error.
    if session_id:
        try:
            from app.models import ChatMessage
            from app.services.care_engine import _get_or_create_session, _resolve_customer

            session = await _get_or_create_session(db, bank, session_id, "mobile_app")
            customer = await _resolve_customer(db, bank, customer_external_id)
            if customer is not None and session.customer_id is None:
                session.customer_id = customer.id
            kind = "photo" if resource_type == "image" else "document"
            db.add(
                ChatMessage(
                    session_id=session.id,
                    role="user",
                    content=f"[attached a {kind}: {name}]",
                    intent="ATTACHMENT",
                )
            )
            db.add(
                ChatMessage(
                    session_id=session.id,
                    role="assistant",
                    content=(
                        f"Thanks — I've got your {kind} (**{name}**) and attached it to this "
                        "conversation.\n\nI can't read what's inside it myself, but it's now on "
                        "file and our team can see it. Tell me in your own words what it shows "
                        "and I'll take it from there — or say **talk to agent** and I'll pass "
                        "you to someone who can open it."
                    ),
                    intent="ATTACHMENT",
                )
            )
            await db.flush()
        except Exception as exc:  # noqa: BLE001 - never fail a stored upload on bookkeeping
            _logger.warning(
                "care_upload_transcript_failed",
                tenant_id=str(bank.id),
                error=str(exc),
            )

    return CareUploadOut(
        download_url=download_url,
        expires_in_seconds=ttl,
        public_id=stored_public_id,
        resource_type=stored_resource_type,
        filename=name,
        size_bytes=len(content),
    )


class SessionMessageOut(BaseModel):
    """One message in the conversation, as the customer's app should render it."""

    id: uuid.UUID
    role: str
    content: str
    intent: str | None = None
    created_at: datetime


class SessionMessagesOut(BaseModel):
    messages: List[SessionMessageOut]
    # True while a person owns the conversation. The client polls only while this holds, so it
    # tells the app both what to render and when to stop asking.
    handoff_active: bool
    reference_code: str | None = None
    # The agent's first name, for display beside their messages. Deliberately not their email or
    # user id: this field is rendered in the customer's chat, and an internal identifier shown
    # there is both unreadable and a disclosure the agent never agreed to.
    assigned_to: str | None = None
    cursor: datetime | None = None


class CurrentSessionOut(BaseModel):
    """The conversation this customer is in, whichever device is asking."""

    session_id: str
    # True when this call created the conversation — the app uses it to know the greeting is new
    # rather than replayed history, and to show the opening chips.
    created: bool
    suggested_actions: List[str] = []


@router.get("/session/current", response_model=CurrentSessionOut)
async def current_session(
    bank: TenantBank = Depends(resolve_tenant),
    db: AsyncSession = Depends(get_db),
    customer_external_id: str = Depends(resolve_end_user),
):
    """Which conversation this customer is in — the same one on every device.

    The app used to mint its own id (``sess-<epoch millis>``) and keep it in device storage, so a
    customer with a phone and a tablet had two unrelated conversations and neither showed the
    other's messages. Nothing was lost; the backend was faithfully keeping apart two sessions it
    had been told were different. A conversation belongs to a customer, not to a handset, so the
    id has to be assigned by the only party that can see all their devices — this one.

    Returns the customer's most recent open conversation, or opens one and seeds the greeting.
    """
    # Provisioned if this is the first we have heard of them, for the same reason the chat path
    # does it: the account id came out of a signed JWT the bank issued, so they are the bank's
    # customer whether or not our last import covered them.
    #
    # It is also what makes the sync below work at all. Sessions hang off `customer.id`, so a
    # customer we had no row for matched nothing, fell through to the branch that opens a new
    # conversation, and got a fresh empty chat on every single call — not merely a second
    # conversation on a second device, but a new one each time the app was reopened on the same
    # one. The transcript was being written correctly and then orphaned.
    from app.services.care_engine import _resolve_customer

    customer = await _resolve_customer(
        db, bank, customer_external_id, create_if_missing=True
    )

    if customer is not None:
        existing = (
            await db.execute(
                select(ChatSession)
                .where(
                    ChatSession.tenant_id == bank.id,
                    ChatSession.customer_id == customer.id,
                    ChatSession.status == "ACTIVE",
                    ChatSession.ended_at.is_(None),
                )
                .order_by(ChatSession.started_at.desc())
                .limit(1)
            )
        ).scalars().first()
        if existing is not None:
            external = (existing.metadata_ or {}).get("external_session_id")
            if external:
                # The opening chips belong to the *state* of the conversation, not to the moment it
                # was created. The greeting says "tap one of the options below" and stays in the
                # transcript forever, so a customer reopening a chat they never replied to was
                # reading that sentence with nothing underneath it. Offer them whenever the
                # customer has not yet said anything.
                said_something = (
                    await db.execute(
                        select(ChatMessage.id)
                        .where(ChatMessage.session_id == existing.id, ChatMessage.role == "user")
                        .limit(1)
                    )
                ).first()
                return CurrentSessionOut(
                    session_id=str(external),
                    created=False,
                    suggested_actions=[] if said_something else care_greeting.OPENING_ACTIONS,
                )

    # Nothing open: start one. The id is generated here rather than by the client for the reason
    # above, and is random rather than sequential — a session id is a bearer of the transcript, and
    # `sess-<millis>` is guessable by anyone who knows roughly when a customer signed in.
    external_id = f"sess-{uuid.uuid4().hex}"
    session = ChatSession(
        tenant_id=bank.id,
        customer_id=customer.id if customer is not None else None,
        channel="mobile_app",
        metadata_={"external_session_id": external_id},
    )
    db.add(session)
    await db.flush()

    # Greet, by name where the bank's own systems can tell us one. A failure to reach the core
    # banking API must not cost the customer their greeting, so the name is best-effort.
    customer_name = None
    if customer is not None:
        try:
            profile = await fetch_account_profile(db, bank=bank, customer=customer)
            if profile.ok:
                customer_name = profile.customer_name
        except Exception:  # noqa: BLE001 - a greeting is not worth failing the request over
            customer_name = None

    for msg in care_greeting.opening_messages(bank, customer_name=customer_name):
        db.add(
            ChatMessage(
                session_id=session.id,
                role="assistant",
                content=msg["content"],
                intent=msg["intent"],
            )
        )
    await db.flush()

    return CurrentSessionOut(
        session_id=external_id,
        created=True,
        suggested_actions=care_greeting.OPENING_ACTIONS,
    )


@router.get("/sessions/{session_id}/messages", response_model=SessionMessagesOut)
async def session_messages(
    session_id: str,
    since: datetime | None = Query(
        default=None,
        description="Return messages created strictly after this timestamp. Use the cursor from the previous call.",
    ),
    limit: int = Query(default=50, ge=1, le=200),
    bank: TenantBank = Depends(resolve_tenant),
    db: AsyncSession = Depends(get_db),
    customer_external_id: str = Depends(resolve_end_user),
):
    """New messages in this conversation, including anything an agent has said.

    This exists because the reply stream is per-turn: `/care/chat/stream` opens on a request and
    closes when that reply is finished, so a human replying ten minutes later has nothing to write
    to. The app polls here while a handoff is active.

    Polling rather than a held-open connection is deliberate. An agent's reply may be produced by a
    different worker than the one holding the customer's socket, so a push design needs a fanout
    layer (Redis, LISTEN/NOTIFY) that then has to be up for chat to work at all. This has no such
    failure mode, survives the app being backgrounded, and is bounded by `since`.
    """
    # The client addresses a session by its own string id, which lives in metadata rather than
    # being the primary key — the same lookup _get_or_create_session does.
    session = (
        await db.execute(
            select(ChatSession).where(
                ChatSession.tenant_id == bank.id,
                ChatSession.metadata_["external_session_id"].as_string() == session_id,
            )
        )
    ).scalars().first()
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")

    # A session id is guessable, and this returns a transcript, so ownership is checked rather
    # than assumed: the token's customer must be the customer on the session.
    customer = (
        await db.execute(
            select(Customer).where(
                Customer.tenant_id == bank.id, Customer.external_id == customer_external_id
            )
        )
    ).scalars().first()
    if session.customer_id is not None and (customer is None or session.customer_id != customer.id):
        raise HTTPException(status_code=403, detail="Session belongs to another customer")

    stmt = select(ChatMessage).where(ChatMessage.session_id == session.id)
    if since is not None:
        # Catching up: everything after the cursor, oldest first, and the limit caps how far
        # forward one call travels. The client asks again with the new cursor.
        rows = list(
            (
                await db.execute(
                    stmt.where(ChatMessage.created_at > since)
                    .order_by(ChatMessage.created_at.asc())
                    .limit(limit)
                )
            ).scalars().all()
        )
    else:
        # Opening the conversation: the *most recent* `limit` messages, not the first ones.
        #
        # This was one query for both cases, ascending with a limit, which is right for a
        # catch-up and exactly backwards for a transcript load — a conversation longer than the
        # limit returned its oldest 50 messages and silently dropped everything since. One
        # session here has 91. The customer reopened the app and read the beginning of a
        # conversation whose ending was missing, which looks like the assistant forgot the last
        # half hour. Fetch the newest by ordering down, then flip so the client still receives
        # them oldest-first.
        rows = list(
            (
                await db.execute(
                    stmt.order_by(ChatMessage.created_at.desc()).limit(limit)
                )
            ).scalars().all()
        )[::-1]

    state = handoff_state(session)
    reference = state.get("reference_code") if state else None
    assigned_to = None
    if state:
        esc = (
            await db.execute(
                select(CareEscalation).where(
                    CareEscalation.tenant_id == bank.id,
                    CareEscalation.reference_code == str(reference or ""),
                )
            )
        ).scalars().first()
        # Resolved to a display name before it leaves the building.
        assigned_to = (
            await agent_identity.display_name(db, esc.assigned_to) if esc is not None else None
        )

    return SessionMessagesOut(
        messages=[
            SessionMessageOut(
                id=m.id,
                role=m.role,
                content=m.content,
                intent=m.intent,
                created_at=m.created_at,
            )
            for m in rows
        ],
        handoff_active=bool(state),
        reference_code=reference,
        assigned_to=assigned_to,
        cursor=rows[-1].created_at if rows else since,
    )


class CustomerMessagesOut(SessionMessagesOut):
    # True when messages older than the ones returned exist. The client pages back with
    # ``before`` rather than guessing from the count.
    has_more: bool = False
    # Timestamp of the oldest message in this page; pass it back as ``before``.
    oldest: datetime | None = None


@router.get("/messages", response_model=CustomerMessagesOut)
async def customer_messages(
    since: datetime | None = Query(
        default=None,
        description="Messages created strictly after this timestamp, oldest first. For catching up.",
    ),
    before: datetime | None = Query(
        default=None,
        description="Messages created strictly before this timestamp. For paging back through history.",
    ),
    limit: int = Query(default=60, ge=1, le=200),
    bank: TenantBank = Depends(resolve_tenant),
    db: AsyncSession = Depends(get_db),
    customer_external_id: str = Depends(resolve_end_user),
):
    """This customer's conversation, across every session they have ever had.

    ``/sessions/{id}/messages`` returns one session, which is right for polling a live handoff
    and wrong for opening the chat. A session is created whenever a client supplies a new id, so
    a customer can accumulate several: one per device before the id was assigned server-side,
    one per reinstall, one for each automated run against their account. Each is intact, and the
    screen was showing only the newest, which reads exactly like the older conversation having
    been deleted. Nothing is deleted. It was simply never asked for.

    So this joins through the session to the customer and ignores session boundaries entirely.
    The transcript a customer sees is now the transcript they had, in the order it happened.
    """
    customer = (
        await db.execute(
            select(Customer).where(
                Customer.tenant_id == bank.id,
                Customer.external_id == customer_external_id,
            )
        )
    ).scalars().first()
    if customer is None:
        # Not an error: a customer who has never opened the chat has no messages, and an empty
        # transcript is the correct answer rather than a 404 the app has to special-case.
        return CustomerMessagesOut(messages=[], handoff_active=False)

    base = (
        select(ChatMessage)
        .join(ChatSession, ChatMessage.session_id == ChatSession.id)
        .where(
            ChatSession.tenant_id == bank.id,
            ChatSession.customer_id == customer.id,
        )
    )

    if since is not None:
        rows = list(
            (
                await db.execute(
                    base.where(ChatMessage.created_at > since)
                    .order_by(ChatMessage.created_at.asc())
                    .limit(limit)
                )
            ).scalars().all()
        )
        has_more = False
    else:
        q = base
        if before is not None:
            q = q.where(ChatMessage.created_at < before)
        # One more than asked for, purely to answer "is there an earlier page?" without a
        # second count query over the whole transcript.
        fetched = list(
            (
                await db.execute(
                    q.order_by(ChatMessage.created_at.desc()).limit(limit + 1)
                )
            ).scalars().all()
        )
        has_more = len(fetched) > limit
        rows = fetched[:limit][::-1]

    # Handoff state belongs to the conversation the customer is in now, which is the newest
    # open session, not whichever session the oldest message in this page came from.
    current = (
        await db.execute(
            select(ChatSession)
            .where(
                ChatSession.tenant_id == bank.id,
                ChatSession.customer_id == customer.id,
                ChatSession.status == "ACTIVE",
                ChatSession.ended_at.is_(None),
            )
            .order_by(ChatSession.started_at.desc())
            .limit(1)
        )
    ).scalars().first()

    state = handoff_state(current) if current is not None else None
    reference = state.get("reference_code") if state else None
    assigned_to = None
    if state:
        esc = (
            await db.execute(
                select(CareEscalation).where(
                    CareEscalation.tenant_id == bank.id,
                    CareEscalation.reference_code == str(reference or ""),
                )
            )
        ).scalars().first()
        assigned_to = (
            await agent_identity.display_name(db, esc.assigned_to) if esc is not None else None
        )

    return CustomerMessagesOut(
        messages=[
            SessionMessageOut(
                id=m.id,
                role=m.role,
                content=m.content,
                intent=m.intent,
                created_at=m.created_at,
            )
            for m in rows
        ],
        handoff_active=bool(state),
        reference_code=reference,
        assigned_to=assigned_to,
        cursor=rows[-1].created_at if rows else since,
        has_more=has_more,
        oldest=rows[0].created_at if rows else None,
    )


class PushRegisterIn(BaseModel):
    token: str = Field(..., min_length=8, max_length=512)
    platform: str = Field(..., pattern="^(ios|android|web)$")
    app_version: str | None = Field(default=None, max_length=32)


class PushRegisterOut(BaseModel):
    registered: bool
    # What the customer can honestly be told. False means notifications are recorded but not
    # delivered (mirror), or switched off for this bank — the app should not promise alerts then.
    delivery_live: bool


@router.post("/push/register", response_model=PushRegisterOut)
async def register_push_token(
    payload: PushRegisterIn,
    bank: TenantBank = Depends(resolve_tenant),
    db: AsyncSession = Depends(get_db),
    customer_external_id: str = Depends(resolve_end_user),
):
    """Register this device so the customer can be reached when the app is closed.

    Called on every launch, not just the first: tokens rotate, and a device that has been quiet for
    months is indistinguishable from a deleted app unless the app keeps saying it is still here.

    The customer is identified by their token, never by the body — the same rule as the chat
    endpoints, and here it decides who receives their notifications.
    """
    row = await push_notifications.register_token(
        db,
        bank,
        customer_external_id,
        token=payload.token.strip(),
        platform=payload.platform,
        app_version=payload.app_version,
    )
    return PushRegisterOut(
        registered=row is not None,
        delivery_live=push_notifications.resolve_mode(bank) == push_notifications.MODE_LIVE,
    )


@router.delete("/push/register", response_model=PushRegisterOut)
async def unregister_push_token(
    token: str = Query(..., min_length=8, max_length=512),
    bank: TenantBank = Depends(resolve_tenant),
    db: AsyncSession = Depends(get_db),
    customer_external_id: str = Depends(resolve_end_user),
):
    """Stop notifying this device — when the customer turns alerts off, or signs out."""
    await push_notifications.disable_token(db, bank, token.strip())
    return PushRegisterOut(registered=False, delivery_live=False)
