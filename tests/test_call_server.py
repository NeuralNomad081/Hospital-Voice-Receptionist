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
