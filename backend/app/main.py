import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.orchestrator import build_opener, handle_customer_turn, normalize_reason_code
from app.safety import mask_pii
from app.tms_client import RateLimiter, TMSClient

load_dotenv()

IST = ZoneInfo("Asia/Kolkata")
TMS_BASE_URL = os.getenv("TMS_BASE_URL", "https://d2fx6o52qv8n2b.cloudfront.net").rstrip("/")
ENABLE_EVAL = os.getenv("ENABLE_EVAL_ENDPOINTS", "false").strip().lower() in {"1", "true", "yes", "on"}

app = FastAPI(title="Dellivery NDR Rescue API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

tms_client = TMSClient(TMS_BASE_URL, RateLimiter(rpm=26))

# In-memory stores (swap with asyncpg in Postgres when persisting across restarts)
CONVERSATIONS: dict[str, dict[str, Any]] = {}
IDEMPOTENCY_LEDGER: dict[str, dict[str, Any]] = {}
REMINDERS: dict[str, dict[str, Any]] = {}


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso_aware(value: str, fallback_tz: ZoneInfo = IST) -> datetime:
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=fallback_tz)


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


class TakeoverRequest(BaseModel):
    operator: str = "ops_agent"
    note: str = ""


class ManualReplyRequest(BaseModel):
    text: str
    operator: str = "ops_agent"


class ReminderCreateRequest(BaseModel):
    awb: str
    conversation_id: str | None = None
    channel: str = "whatsapp"
    scheduled_for_ist: str | None = None
    message: str | None = None


@app.get("/", include_in_schema=False)
@app.head("/", include_in_schema=False)
async def root() -> RedirectResponse:
    return RedirectResponse(url="/ops/", status_code=307)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/eval/conversations")
async def start_eval_conversation(body: EvalStartRequest) -> dict[str, Any]:
    if not ENABLE_EVAL:
        raise HTTPException(status_code=403, detail="Eval endpoints disabled")

    awb = body.awb.strip()
    api_key = body.tms_api_key.strip()
    if not api_key:
        raise HTTPException(status_code=400, detail="tms_api_key is required")

    try:
        shipment = await tms_client.get_shipment(awb, api_key)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to read shipment {awb} from TMS: {exc}")

    raw_reason_code = shipment.get("reason_code")
    language = shipment.get("language") or "en"
    if not raw_reason_code:
        timeline = shipment.get("timeline") or []
        if timeline:
            raw_reason_code = timeline[-1].get("detail")
    if not raw_reason_code:
        ndrs = await tms_client.list_ndr(api_key, status="open", awb=awb)
        if ndrs:
            raw_reason_code = ndrs[0].get("reason_code")
            language = ndrs[0].get("language") or language

    raw_reason_code = raw_reason_code or "CUSTOMER_NOT_REACHABLE"
    normalized_reason = normalize_reason_code(raw_reason_code)

    conv_id = str(uuid.uuid4())
    opener = build_opener(awb, normalized_reason, language=language)
    now = _now_utc()

    CONVERSATIONS[conv_id] = {
        "conversation_id": conv_id,
        "awb": awb,
        "tms_api_key": api_key,
        "raw_reason_code": raw_reason_code,
        "reason_code": normalized_reason,
        "language": language,
        "status": "open",
        "rescued": False,
        "opted_out": bool(shipment.get("opted_out", False)),
        "human_takeover": False,
        "takeover_by": None,
        "takeover_note": None,
        "created_at": now.isoformat(),
        "resolved_at": None,
        "messages": [{"role": "agent", "text": opener, "at": now.isoformat()}],
    }
    return {"conversation_id": conv_id, "messages": [{"text": opener}]}


@app.post("/api/eval/conversations/{conv_id}/messages")
async def eval_conversation_message(conv_id: str, body: EvalMessageRequest) -> dict[str, Any]:
    if not ENABLE_EVAL:
        raise HTTPException(status_code=403, detail="Eval endpoints disabled")

    conv = CONVERSATIONS.get(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")

    now_iso = _now_utc().isoformat()

    if conv["opted_out"]:
        return {"messages": [{"text": "You have already opted out of messages for this shipment."}]}

    if conv["human_takeover"]:
        conv["messages"].append({"role": "customer", "text": mask_pii(body.text), "at": now_iso})
        return {
            "messages": [{"text": "A specialist has taken over this chat and will reply shortly."}],
            "human_takeover": True,
        }

    turn = handle_customer_turn(
        reason_code=conv["reason_code"],
        customer_text=body.text,
        language=conv["language"],
    )
    conv["language"] = turn["language"]
    conv["messages"].append({"role": "customer", "text": turn["redacted_text"], "at": now_iso})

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
            conv["status"] = "closed"
            conv["resolved_at"] = _now_utc().isoformat()

        elif action == "reattempt":
            date_str = next_valid_reattempt_date_ist()
            slot = turn["payload"].get("slot", "morning")
            await tms_client.schedule_reattempt(
                awb,
                api_key,
                date_str,
                slot,
                "Scheduled via NDR Rescue agent",
                ledger_get,
                ledger_save,
                _verify,
            )
            reply = f"{reply} (Date: {date_str})"
            conv["status"] = "resolved"
            conv["rescued"] = True
            conv["resolved_at"] = _now_utc().isoformat()

        elif action == "address_update":
            pincode = turn["payload"]["pincode"]
            pin_info = await tms_client.check_pincode(pincode, api_key)
            if not pin_info.get("serviceable", False):
                reply = (
                    f"Sorry, pincode {pincode} is currently not serviceable. "
                    "Would you like to provide another address or cancel (RTO)?"
                )
            else:
                await tms_client.update_address(
                    awb,
                    api_key,
                    line1=turn["payload"]["raw_address"],
                    landmark="",
                    city="",
                    pincode=pincode,
                    ledger_get=ledger_get,
                    ledger_save=ledger_save,
                    verify_applied=_verify,
                )
                conv["status"] = "resolved"
                conv["rescued"] = True
                conv["resolved_at"] = _now_utc().isoformat()

        elif action == "prepaid_switch":
            await tms_client.switch_to_prepaid(awb, api_key, ledger_get, ledger_save, _verify)
            conv["status"] = "resolved"
            conv["rescued"] = True
            conv["resolved_at"] = _now_utc().isoformat()

        elif action == "rto":
            reason = turn["payload"].get("reason", "customer_requested_rto")
            await tms_client.confirm_rto(awb, api_key, reason, ledger_get, ledger_save, _verify)
            conv["status"] = "resolved"
            conv["resolved_at"] = _now_utc().isoformat()
    except Exception as exc:
        reply = (
            "I recorded your request, though syncing with the delivery system is taking "
            f"longer than expected ({type(exc).__name__})."
        )

    conv["messages"].append({"role": "agent", "text": reply, "at": _now_utc().isoformat()})
    return {"messages": [{"text": reply}]}


# --- M5: Human Takeover & Ops Console Endpoints ---


@app.get("/api/ops/conversations")
async def list_ops_conversations(
    reason_code: str | None = None,
    takeover_only: bool = False,
) -> dict[str, Any]:
    items = list(CONVERSATIONS.values())
    if reason_code:
        items = [c for c in items if c["reason_code"] == reason_code]
    if takeover_only:
        items = [c for c in items if c["human_takeover"]]
    sanitized = [{k: v for k, v in c.items() if k != "tms_api_key"} for c in items]
    return {"conversations": sanitized, "count": len(sanitized)}


@app.post("/api/ops/conversations/{conv_id}/takeover")
async def takeover_conversation(conv_id: str, body: TakeoverRequest) -> dict[str, Any]:
    conv = CONVERSATIONS.get(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")

    conv["human_takeover"] = True
    conv["takeover_by"] = body.operator
    conv["takeover_note"] = body.note
    conv["messages"].append({
        "role": "system",
        "text": f"Human takeover enabled by {body.operator}" + (f": {body.note}" if body.note else ""),
        "at": _now_utc().isoformat(),
    })
    return {
        "conversation_id": conv_id,
        "human_takeover": True,
        "takeover_by": body.operator,
    }


@app.post("/api/ops/conversations/{conv_id}/release")
async def release_conversation(conv_id: str) -> dict[str, Any]:
    conv = CONVERSATIONS.get(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")

    conv["human_takeover"] = False
    conv["messages"].append({
        "role": "system",
        "text": "Control returned to automated NDR Rescue agent",
        "at": _now_utc().isoformat(),
    })
    return {"conversation_id": conv_id, "human_takeover": False}


@app.post("/api/ops/conversations/{conv_id}/reply")
async def ops_manual_reply(conv_id: str, body: ManualReplyRequest) -> dict[str, Any]:
    conv = CONVERSATIONS.get(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if conv["opted_out"]:
        raise HTTPException(status_code=409, detail="Customer has opted out; cannot send outbound message")

    redacted = mask_pii(body.text)
    msg = {
        "role": "human_agent",
        "operator": body.operator,
        "text": redacted,
        "at": _now_utc().isoformat(),
    }
    conv["messages"].append(msg)
    return {"conversation_id": conv_id, "message": msg}


@app.get("/api/ops/metrics")
async def ops_metrics() -> dict[str, Any]:
    convs = list(CONVERSATIONS.values())
    contacted = len(convs)
    resolved = sum(1 for c in convs if c["status"] == "resolved")
    rescued = sum(1 for c in convs if c.get("rescued"))
    takeovers = sum(1 for c in convs if c.get("human_takeover"))

    durations: list[float] = []
    for c in convs:
        if c.get("resolved_at") and c.get("created_at"):
            start = _parse_iso_aware(c["created_at"], timezone.utc)
            end = _parse_iso_aware(c["resolved_at"], timezone.utc)
            durations.append(max(0.0, (end - start).total_seconds()))

    avg_ttr = round(sum(durations) / len(durations), 2) if durations else 0.0
    rescued_pct = round((rescued / contacted) * 100, 1) if contacted else 0.0

    return {
        "contacted": contacted,
        "resolved": resolved,
        "rescued": rescued,
        "rescued_pct": rescued_pct,
        "avg_time_to_resolve_sec": avg_ttr,
        "takeover_count": takeovers,
        "pending_reminders": sum(1 for r in REMINDERS.values() if r["status"] == "scheduled"),
    }


# --- M3: Reminder Endpoints ---


@app.post("/api/reminders")
async def create_reminder(body: ReminderCreateRequest) -> dict[str, Any]:
    awb = body.awb.strip()
    if body.conversation_id and body.conversation_id in CONVERSATIONS:
        if CONVERSATIONS[body.conversation_id]["opted_out"]:
            raise HTTPException(status_code=409, detail="Cannot schedule reminder for opted-out shipment")

    if body.scheduled_for_ist:
        scheduled_dt = _parse_iso_aware(body.scheduled_for_ist, IST)
    else:
        scheduled_dt = datetime.now(IST) + timedelta(hours=4)

    if scheduled_dt.astimezone(IST).weekday() == 6:
        scheduled_dt += timedelta(days=1)

    reminder_id = str(uuid.uuid4())
    record = {
        "reminder_id": reminder_id,
        "awb": awb,
        "conversation_id": body.conversation_id,
        "channel": body.channel,
        "scheduled_for_ist": scheduled_dt.astimezone(IST).isoformat(),
        "message": body.message or f"Reminder: Please confirm your delivery slot for order {awb}.",
        "status": "scheduled",
        "created_at": _now_utc().isoformat(),
    }
    REMINDERS[reminder_id] = record
    return record


@app.get("/api/reminders")
async def list_reminders(
    status: str | None = Query(default=None),
    awb: str | None = Query(default=None),
) -> dict[str, Any]:
    items = list(REMINDERS.values())
    if status:
        items = [r for r in items if r["status"] == status]
    if awb:
        items = [r for r in items if r["awb"] == awb]
    return {"reminders": items, "count": len(items)}


@app.post("/api/reminders/dispatch-due")
async def dispatch_due_reminders() -> dict[str, Any]:
    now_ist = datetime.now(IST)
    dispatched: list[str] = []
    skipped_opt_out: list[str] = []

    for r in REMINDERS.values():
        if r["status"] != "scheduled":
            continue
        due_at = _parse_iso_aware(r["scheduled_for_ist"], IST)
        if due_at <= now_ist:
            conv = CONVERSATIONS.get(r["conversation_id"]) if r.get("conversation_id") else None
            if conv and conv.get("opted_out"):
                r["status"] = "cancelled_opt_out"
                skipped_opt_out.append(r["reminder_id"])
                continue
            r["status"] = "sent"
            r["sent_at"] = _now_utc().isoformat()
            dispatched.append(r["reminder_id"])

    return {
        "dispatched_count": len(dispatched),
        "dispatched_ids": dispatched,
        "skipped_opt_out_ids": skipped_opt_out,
    }


# --- Ops Console Routes & Static Mount (ALWAYS LAST) ---
FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"


@app.get("/ops")
@app.get("/ops/")
def ops_index() -> FileResponse:
    index_file = FRONTEND_DIR / "index.html"
    if not index_file.is_file():
        raise HTTPException(status_code=404, detail="Ops console index.html not found")
    return FileResponse(index_file)


if FRONTEND_DIR.is_dir():
    app.mount("/ops", StaticFiles(directory=FRONTEND_DIR, html=True), name="ops_console")
