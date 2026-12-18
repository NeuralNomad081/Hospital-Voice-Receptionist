"""
server.py
Always-on service that answers phone calls. Run: python -m call_service.server

  GET  /health        liveness
  POST /plivo/answer  Plivo answer URL → XML that opens a bidirectional stream to /ws
  WS   /ws            media stream (Exotel Voicebot applet, or Plivo <Stream>)

Exotel sends the caller number in its `start` event; Plivo doesn't, so the answer
URL passes it to the stream as a query parameter.
"""
import logging
import os
from html import escape
from urllib.parse import quote

import uvicorn
from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import Response
from pipecat.runner.utils import parse_telephony_websocket

from app.graph.builder import setup_checkpointer, teardown_checkpointer
from app.logging_filters import install_pii_filter
from call_service.bot import run_bot

logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)-8s  %(name)s — %(message)s")
install_pii_filter()
logger = logging.getLogger(__name__)


async def lifespan(_app):
    await setup_checkpointer()
    yield
    await teardown_checkpointer()


app = FastAPI(title="Assistant call service", lifespan=lifespan)


@app.get("/health")
async def health():
    return {"status": "ok"}


def plivo_answer_xml(host: str, from_number: str) -> str:
    ws_url = f"wss://{host}/ws?from={quote(from_number)}"
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n<Response><Stream bidirectional="true" keepCallAlive="true" '
        f'contentType="audio/x-mulaw;rate=8000">{escape(ws_url)}</Stream></Response>'
    )


@app.post("/plivo/answer")
async def plivo_answer(request: Request):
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
    from_raw = data.from_number or websocket.query_params.get("from")
    await run_bot(websocket, provider, data.call_id, data.stream_id, from_raw)


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8080")))  # noqa: S104
