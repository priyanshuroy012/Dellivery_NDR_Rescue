import hashlib
import hmac
import os
import time
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field


app = FastAPI(title="Dellivery NDR Rescue")
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("ALLOWED_ORIGINS", "http://localhost:5173").split(","),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH"],
    allow_headers=["*"],
)

ENABLE_EVAL_HOOKS = os.getenv("ENABLE_EVAL_HOOKS", "false").lower() == "true"
WEBHOOK_SECRET = os.getenv("TMS_WEBHOOK_SECRET", "")


class EvalStartRequest(BaseModel):
    awb: str = Field(min_length=3)
    tms_api_key: str = Field(min_length=4)


class EvalMessageRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


def verify_hmac(raw_body: bytes, signature: str | None, ts_header: str | None) -> None:
    if not WEBHOOK_SECRET or not signature or not ts_header:
        raise HTTPException(status_code=401, detail="Missing webhook signature")
    try:
        ts = int(ts_header)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="Invalid timestamp") from exc
    if abs(int(time.time()) - ts) > 300:
        raise HTTPException(status_code=401, detail="Stale webhook timestamp")
    expected = hmac.new(WEBHOOK_SECRET.encode(), f"{ts}.".encode() + raw_body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise HTTPException(status_code=403, detail="Invalid signature")


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/webhooks/ndr")
async def ingest_ndr_webhook(
    request: Request,
    x_signature: str | None = Header(default=None),
    x_timestamp: str | None = Header(default=None),
):
    raw = await request.body()
    verify_hmac(raw, x_signature, x_timestamp)
    return {"accepted": True}


@app.post("/api/eval/conversations")
async def eval_start_conversation(req: EvalStartRequest):
    if not ENABLE_EVAL_HOOKS:
        raise HTTPException(status_code=404)
    # Phase 2/3: fetch NDR from TMS_BASE_URL using req.tms_api_key, persist state, return opener.
    return {"conversation_id": f"conv_{req.awb}", "messages": [{"text": "NDR session initialized."}]}


@app.post("/api/eval/conversations/{conversation_id}/messages")
async def eval_send_message(conversation_id: str, req: EvalMessageRequest):
    if not ENABLE_EVAL_HOOKS:
        raise HTTPException(status_code=404)
    # Phase 2/3: STOP check, takeover lock, PII mask, state machine, idempotent TMS write-back.
    return {"messages": [{"text": "Received."}]}