from app.config import settings
from call_service.bot import greeting
from call_service.server import plivo_answer_xml


def test_plivo_answer_xml_streams_back_with_signed_caller(monkeypatch):
    monkeypatch.setattr(settings, "call_stream_secret", "s")
    xml = plivo_answer_xml("calls.example.com", "+919876543210")
    assert 'bidirectional="true"' in xml
    assert "wss://calls.example.com/ws?from=%2B919876543210&amp;exp=" in xml
    assert "&amp;sig=" in xml


def test_greeting_unknown_names_owner_only(monkeypatch):
    monkeypatch.setattr(settings, "owner_first_name", "Alex")
    assert greeting("unknown", None).startswith("Hi, you've reached Alex's assistant.")
    assert greeting("known", "Riya Sharma").startswith("Hi Riya,")


def test_call_service_needs_groq_and_a_stream_secret_in_production(monkeypatch):
    import pytest

    from app.config import settings
    from call_service import server

    monkeypatch.setattr(settings, "groq_api_key", "")
    with pytest.raises(RuntimeError, match="GROQ_API_KEY"):
        server.check_config()
    monkeypatch.setattr(settings, "groq_api_key", "k")
    monkeypatch.setattr(settings, "env", "production")
    monkeypatch.setattr(settings, "call_stream_secret", "")
    with pytest.raises(RuntimeError, match="CALL_STREAM_SECRET"):
        server.check_config()
    monkeypatch.setattr(settings, "call_stream_secret", "s")
    server.check_config()
