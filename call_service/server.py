"""
server.py
Always-on service that answers phone calls. Run: python -m call_service.server

  GET  /health        liveness
  POST /plivo/answer  Plivo answer URL → XML that opens a bidirectional stream to /ws
  WS   /ws            media stream (Exotel Voicebot applet, or Plivo <Stream>)

Exotel sends the caller number in its `start` event; Plivo doesn't, so the answer
URL passes it to the stream in a signed query string. Both are authenticated with
CALL_STREAM_SECRET (see stream_auth.py); unauthenticated sockets are closed.
"""

import logging
import os
import sys
from html import escape
from urllib.parse import urlencode

import uvicorn
from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import Response
from loguru import logger as loguru_logger
from pipecat.runner.utils import parse_telephony_websocket

from app.config import settings
from app.graph.builder import setup_checkpointer, teardown_checkpointer
from app.logging_filters import install_pii_filter, redact
from call_service.bot import run_bot
from call_service.stream_auth import authorize_stream, key_ok, sign_stream_params


def configure_loguru(sink=sys.stderr) -> None:
    """Pipecat logs through loguru (DEBUG by default, with caller numbers and TTS text): INFO + redaction."""
    loguru_logger.remove()
    loguru_logger.add(
        sink,
        level="INFO",
        format="{time} | {level} | {name} — {extra[redacted]}",
        filter=lambda record: record["extra"].update(redacted=redact(record["message"])) or True,
    )


logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)-8s  %(name)s — %(message)s")
install_pii_filter()
configure_loguru()
logger = logging.getLogger(__name__)


def check_config() -> None:
    """Phone calls are optional, but a call service that is deployed must be able to hear and be safe."""
    missing = [name for name in ("groq_api_key",) if not getattr(settings, name)]
    if settings.env.lower() == "production" and not settings.call_stream_secret:
        missing.append("call_stream_secret")
    if missing:
        raise RuntimeError(f"Call service config missing: {', '.join(n.upper() for n in missing)}")


async def lifespan(_app):
    check_config()
    await setup_checkpointer()
    yield
    await teardown_checkpointer()


app = FastAPI(title="Assistant call service", lifespan=lifespan)


@app.get("/health")
async def health():
    return {"status": "ok"}


def plivo_answer_xml(host: str, from_number: str) -> str:
    ws_url = f"wss://{host}/ws?{urlencode(sign_stream_params(from_number))}"
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n<Response><Stream bidirectional="true" keepCallAlive="true" '
        f'contentType="audio/x-mulaw;rate=8000">{escape(ws_url)}</Stream></Response>'
    )


@app.post("/plivo/answer")
async def plivo_answer(request: Request, key: str = ""):
    if not key_ok(key):
        raise HTTPException(status_code=403, detail="Forbidden")
    form = await request.form()
    host = request.headers.get("host", "")
    return Response(plivo_answer_xml(host, str(form.get("From", ""))), media_type="application/xml")


@app.websocket("/ws")
async def media_stream(websocket: WebSocket):
    await websocket.accept()
    provider, data = await parse_telephony_websocket(websocket)
    if provider not in ("exotel", "plivo") or not data.call_id or not data.stream_id:
        logger.warning("Rejected stream from unsupported provider %s", provider)
        await websocket.close()
        return
    allowed, from_raw = authorize_stream(provider, dict(websocket.query_params), data.from_number)
    if not allowed:
        logger.warning("Rejected unauthenticated %s stream", provider)
        await websocket.close(code=1008)
        return
    await run_bot(websocket, provider, data.call_id, data.stream_id, from_raw)


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8080")))  # noqa: S104
