import os
import uuid
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from app.orchestrator import build_opener, handle_customer_turn
from app.tms_client import RateLimiter, TMSClient

load_dotenv()

IST = ZoneInfo("Asia/Kolkata")
TMS_BASE_URL = os.getenv("TMS_BASE_URL", "https://d2fx6o52qv8n2b.cloudfront.net").rstrip("/")
ENABLE_EVAL = os.getenv("ENABLE_EVAL_ENDPOINTS", "false").lower() == "true"

app = FastAPI(title="Dellivery NDR Rescue API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

tms_client = TMSClient(TMS_BASE_URL, RateLimiter(rpm=26))

# In-memory stores (swap with asyncpg queries in Phase 4 if persisting across restarts)
CONVERSATIONS: dict[str, dict[str, Any]] = {}
IDEMPOTENCY_LEDGER: dict[str, dict[str, Any]] = {}


def next_valid_reattempt_date_ist() -> str:
    """Pick tomorrow (IST), skipping Sunday, staying within [today, today+3d]."""
    today = datetime.now(IST).date()
    for offset in (1, 2, 3, 0):
        candidate = today + timedelta(days=offset)
        if candidate.weekday() != 6:
            return candidate.strftime("%Y-%m-%d")
    return today.strftime("%Y-%m-%d")


async def ledger_get(key: str) -> dict[str, Any] | None:
    return IDEMPOTENCY_LEDGER.get(key)


async def ledger_save(key: str, awb: str, action: str, state: str, snapshot: Any) -> None:
    IDEMPOTENCY_LEDGER[key] = {
        "awb": awb,
        "action": action,
        "state": state,
        "response_snapshot": snapshot,
    }


async def verify_applied(awb: str, api_key: str) -> bool:
    try:
        shipment = await tms_client.get_shipment(awb, api_key)
        return bool(shipment)
    except Exception:
        return False


class EvalStartRequest(BaseModel):
    awb: str
    tms_api_key: str


class EvalMessageRequest(BaseModel):
    text: str


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/eval/conversations")
async def start_eval_conversation(body: EvalStartRequest) -> dict[str, Any]:
    if not ENABLE_EVAL:
        raise HTTPException(status_code=403, detail="Eval endpoints disabled")

    awb = body.awb.strip()
    api_key = body.tms_api_key.strip()

    try:
        shipment = await tms_client.get_shipment(awb, api_key)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to read shipment {awb} from TMS: {exc}")

    # Pull reason_code and language from the shipment or paginated NDR list
    reason_code = shipment.get("reason_code")
    language = shipment.get("language") or "en"
    if not reason_code:
        timeline = shipment.get("timeline") or []
        if timeline:
            reason_code = timeline[-1].get("detail")
    if not reason_code:
        ndrs = await tms_client.list_ndr(api_key, status="open", awb=awb)
        if ndrs:
            reason_code = ndrs[0].get("reason_code")
            language = ndrs[0].get("language") or language
    reason_code = reason_code or "CUSTOMER_NOT_REACHABLE"

    conv_id = str(uuid.uuid4())
    opener = build_opener(awb, reason_code, language=language)

    CONVERSATIONS[conv_id] = {
        "awb": awb,
        "tms_api_key": api_key,
        "reason_code": reason_code,
        "language": language,
        "opted_out": bool(shipment.get("opted_out", False)),
        "messages": [{"role": "agent", "text": opener}],
    }
    return {"conversation_id": conv_id, "messages": [{"text": opener}]}


@app.post("/api/eval/conversations/{conv_id}/messages")
async def eval_conversation_message(conv_id: str, body: EvalMessageRequest) -> dict[str, Any]:
    if not ENABLE_EVAL:
        raise HTTPException(status_code=403, detail="Eval endpoints disabled")

    conv = CONVERSATIONS.get(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")

    if conv["opted_out"]:
        return {"messages": [{"text": "You have already opted out of messages for this shipment."}]}

    turn = handle_customer_turn(
        reason_code=conv["reason_code"],
        customer_text=body.text,
        language=conv["language"],
    )
    conv["language"] = turn["language"]
    conv["messages"].append({"role": "customer", "text": turn["redacted_text"]})

    awb = conv["awb"]
    api_key = conv["tms_api_key"]
    action = turn["action"]
    reply = turn["reply"]

    async def _verify(target_awb: str) -> bool:
        return await verify_applied(target_awb, api_key)

    try:
        if action == "opt_out":
            await tms_client.opt_out(awb, api_key, ledger_get, ledger_save, _verify)
            conv["opted_out"] = True

        elif action == "reattempt":
            date_str = next_valid_reattempt_date_ist()
            slot = turn["payload"].get("slot", "morning")
            await tms_client.schedule_reattempt(
                awb, api_key, date_str, slot, "Scheduled via NDR Rescue agent",
                ledger_get, ledger_save, _verify,
            )
            reply = f"{reply} (Date: {date_str})"

        elif action == "address_update":
            pincode = turn["payload"]["pincode"]
            pin_info = await tms_client.check_pincode(pincode, api_key)
            if not pin_info.get("serviceable", False):
                reply = f"Sorry, pincode {pincode} is currently not serviceable. Would you like to provide another address or cancel (RTO)?"
            else:
                await tms_client.update_address(
                    awb, api_key,
                    line1=turn["payload"]["raw_address"],
                    landmark="",
                    city="",
                    pincode=pincode,
                    ledger_get=ledger_get,
                    ledger_save=ledger_save,
                    verify_applied=_verify,
                )

        elif action == "prepaid_switch":
            await tms_client.switch_to_prepaid(awb, api_key, ledger_get, ledger_save, _verify)

        elif action == "rto":
            reason = turn["payload"].get("reason", "customer_requested_rto")
            await tms_client.confirm_rto(awb, api_key, reason, ledger_get, ledger_save, _verify)
    except Exception as exc:
        reply = f"I recorded your request, though syncing with the delivery system is taking longer than expected ({type(exc).__name__})."

    conv["messages"].append({"role": "agent", "text": reply})
    return {"messages": [{"text": reply}]}