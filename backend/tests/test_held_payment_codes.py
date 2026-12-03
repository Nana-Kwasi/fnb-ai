"""Held payments: approved with a code, and paused when they look like a scam."""

from types import SimpleNamespace


def test_code_in_reads_typed_codes_not_references():
    from app.services.fraud_hold import code_in

    assert code_in("my code is 123456") == "123456"
    assert code_in("123 456") == "123456"
    assert code_in("123-456") == "123456"
    assert code_in("cb-tr-4300d3089310") is None
    assert code_in("1234567") is None
    assert code_in("it was me") is None


def test_reply_asks_for_code_and_warns_never_to_share():
    from app.services.fraud_hold import HeldRelease, release_reply

    text = release_reply(HeldRelease("otp_required"))
    assert "6-digit code" in text and "Never share" in text
    paused = release_reply(HeldRelease("cooling", body={"send_at": "2026-12-03T00:11:52+00:00"}))
    assert "00:11" in paused and "cancel" in paused.lower()


def _bank(minutes=None):
    pol = {} if minutes is None else {"scam_cooling_off_minutes": minutes}
    return SimpleNamespace(tone_config={"fraud_policy": pol})


def test_cooling_off_only_for_recipient_risk_challenges():
    from app.routers.fraud import RECIPIENT_RISK_NOTE, _cooling_off_minutes

    scam = [f"{RECIPIENT_RISK_NOTE} 0.55 at or above 0.50."]
    assert _cooling_off_minutes(_bank(), "REQUEST_OTP", scam) == 15
    assert _cooling_off_minutes(_bank(30), "REQUEST_OTP", scam) == 30
    assert _cooling_off_minutes(_bank(), "REQUEST_OTP", ["Escalated from APPROVE: amount"]) is None
    assert _cooling_off_minutes(_bank(), "BLOCK", scam) is None
    assert _cooling_off_minutes(_bank(0), "REQUEST_OTP", scam) is None
