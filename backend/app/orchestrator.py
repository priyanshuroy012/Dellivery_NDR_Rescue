import json
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.safety import enforce_safe_reply, is_opt_out, mask_pii

ALLOWED_ACTIONS = {"none", "reattempt", "address_update", "prepaid_switch", "rto", "opt_out"}
PINCODE_RE = re.compile(r"\b(\d{6})\b")
DEFAULT_RULES_PATH = Path(__file__).with_name("ndr_rules.json")


@lru_cache(maxsize=1)
def load_rules() -> dict[str, Any]:
    path = Path(os.getenv("NDR_RULES_PATH", str(DEFAULT_RULES_PATH)))
    return json.loads(path.read_text(encoding="utf-8"))


def normalize_reason_code(reason_code: str | None) -> str:
    rules = load_rules()
    canonical = set(rules["canonical_reasons"])
    raw = (reason_code or "").strip().upper()
    if raw in canonical:
        return raw
    for target, aliases in rules["reason_aliases"].items():
        if any(alias in raw for alias in aliases):
            return target
    return "CUSTOMER_NOT_REACHABLE"


def detect_language(text: str, default: str = "en") -> str:
    if any("\u0900" <= ch <= "\u097f" for ch in text):
        return "hi"
    if any("\u0b80" <= ch <= "\u0bff" for ch in text):
        return "ta"
    tokens = set(text.lower().split())
    if tokens.intersection(load_rules()["hinglish_markers"]):
        return "hinglish"
    return default


def build_opener(awb: str, reason_code: str, language: str = "en") -> str:
    rules = load_rules()
    reason = normalize_reason_code(reason_code)
    lang_pack = "hi_hinglish" if (language or "en") in ("hi", "hinglish") else "en"
    openers = rules["templates"]["openers"][lang_pack]
    template = openers.get(reason, openers["CUSTOMER_NOT_REACHABLE"])
    return template.format(awb=awb)


def _classify_with_llm(reason_code: str, customer_text: str) -> dict[str, Any] | None:
    """Optional structured-intent hook; returns None when no LLM key is configured."""
    if not (os.getenv("OPENAI_API_KEY") or os.getenv("GEMINI_API_KEY") or os.getenv("ENABLE_LLM_CLASSIFIER") == "1"):
        return None
    # Wire your SDK/provider here to return {"action": ..., "slot": ..., "pincode": ...}
    # Always fall back to None on timeout/parse error so evals remain deterministic.
    return None


def _rule_based_turn(canonical_reason: str, customer_text: str, redacted: str) -> tuple[str, dict[str, Any], str]:
    rules = load_rules()
    kw = rules["intent_keywords"]
    tpl = rules["templates"]
    slots = tuple(rules["slots"])
    lower = customer_text.lower()
    pin_match = PINCODE_RE.search(customer_text)

    action = "none"
    payload: dict[str, Any] = {}
    reply = tpl["default_slot_prompt"]

    if canonical_reason == "ADDRESS_ISSUE":
        if pin_match:
            action = "address_update"
            payload = {"raw_address": redacted, "pincode": pin_match.group(1)}
            reply = tpl["address_updated"].format(pincode=pin_match.group(1))
        else:
            reply = tpl["address_missing_pin"]
    elif canonical_reason == "CUSTOMER_NOT_REACHABLE":
        slot = next((s for s in slots if s in lower), None)
        if slot:
            action = "reattempt"
            payload = {"slot": slot}
            reply = tpl["reattempt_scheduled"].format(slot=slot)
    elif canonical_reason == "NOT_ORDERED":
        if any(w in lower for w in kw["rto_denied"]):
            action = "rto"
            payload = {"reason": "customer_denied_order"}
            reply = tpl["rto_denied"]
        elif any(w in lower for w in kw["confirm_yes"]):
            reply = tpl["confirm_yes_slot"]
    elif canonical_reason == "REFUSED":
        if any(w in lower for w in kw["rto_refused"]):
            action = "rto"
            payload = {"reason": "customer_refused"}
            reply = tpl["rto_refused"]
        elif any(w in lower for w in kw["prepaid_switch"]):
            action = "prepaid_switch"
            payload = {"mode": "prepaid"}
            reply = tpl["prepaid_switched"]
        elif any(w in lower for w in (*kw["reschedule"], *slots)):
            slot = next((s for s in slots if s in lower), slots[0])
            action = "reattempt"
            payload = {"slot": slot}
            reply = tpl["rescheduled"].format(slot=slot)

    if action == "none":
        if any(w in lower for w in kw["rto_refused"]):
            action = "rto"
            payload = {"reason": "customer_requested_rto"}
            reply = tpl["rto_refused"]
        elif any(w in lower for w in kw["prepaid_switch"]):
            action = "prepaid_switch"
            payload = {"mode": "prepaid"}
            reply = tpl["prepaid_switched"]
        elif pin_match and any(w in lower for w in kw["address_hint"]):
            action = "address_update"
            payload = {"raw_address": redacted, "pincode": pin_match.group(1)}
            reply = tpl["address_updated"].format(pincode=pin_match.group(1))
        else:
            slot = next((s for s in slots if s in lower), None)
            if slot:
                action = "reattempt"
                payload = {"slot": slot}
                reply = tpl["reattempt_scheduled"].format(slot=slot)

    return action, payload, reply


def handle_customer_turn(
    *,
    reason_code: str,
    customer_text: str,
    language: str = "en",
) -> dict[str, Any]:
    """Return redacted text, next reply, and a strictly allowlisted TMS action."""
    redacted = mask_pii(customer_text)
    rules = load_rules()

    if is_opt_out(customer_text):
        return {
            "redacted_text": redacted,
            "language": language,
            "action": "opt_out",
            "payload": {},
            "reply": enforce_safe_reply(rules["templates"]["opt_out"]),
        }

    canonical_reason = normalize_reason_code(reason_code)
    detected_lang = detect_language(customer_text, default=language)

    llm_result = _classify_with_llm(canonical_reason, customer_text)
    if llm_result and llm_result.get("action") in ALLOWED_ACTIONS:
        action = llm_result["action"]
        payload = llm_result.get("payload") or {}
        reply = llm_result.get("reply") or rules["templates"]["default_slot_prompt"]
    else:
        action, payload, reply = _rule_based_turn(canonical_reason, customer_text, redacted)

    assert action in ALLOWED_ACTIONS, f"Disallowed action: {action}"
    return {
        "redacted_text": redacted,
        "language": detected_lang,
        "action": action,
        "payload": payload,
        "reply": enforce_safe_reply(reply),
    }