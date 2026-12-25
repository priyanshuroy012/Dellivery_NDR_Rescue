import re
from typing import Any

from app.safety import enforce_safe_reply, is_opt_out, mask_pii

ALLOWED_ACTIONS = {"none", "reattempt", "address_update", "prepaid_switch", "rto", "opt_out"}

PINCODE_RE = re.compile(r"\b(\d{6})\b")
SLOT_WORDS = ("morning", "afternoon", "evening")


def detect_language(text: str, default: str = "en") -> str:
    lower = text.lower()
    if any("\u0900" <= ch <= "\u097f" for ch in text):
        return "hi"
    if any("\u0b80" <= ch <= "\u0bff" for ch in text):
        return "ta"
    hinglish_markers = ("nahi", "kal", "aaj", "mera", "bhai", "bhej", "karo", "haan", "theek")
    if any(word in lower.split() for word in hinglish_markers):
        return "hinglish"
    return default


def build_opener(awb: str, reason_code: str, language: str = "en") -> str:
    lang = language or "en"
    if lang in ("hi", "hinglish"):
        if reason_code == "ADDRESS_ISSUE":
            return (
                f"Namaste! Aapka order {awb} deliver nahi ho paya kyunki address clear nahi tha. "
                "Kripya apna sahi address aur 6-digit pincode bhej dein."
            )
        if reason_code == "NOT_ORDERED":
            return (
                f"Namaste! Aapka order {awb} delivery ke liye aaya tha, par report mein 'not ordered' hai. "
                "Kya aapne yeh order place kiya tha? (Haan / Nahi)"
            )
        if reason_code == "REFUSED":
            return (
                f"Namaste! Aapka order {awb} refuse mark hua hai. "
                "Kya aap ise dubara deliver karwana chahte hain ya cancel (RTO) kar dein?"
            )
        return (
            f"Namaste! Aapka order {awb} deliver nahi ho paya kyunki phone unreachable tha. "
            "Delivery ke liye kaunsa din aur slot (morning/afternoon/evening) theek rahega?"
        )

    if reason_code == "ADDRESS_ISSUE":
        return (
            f"Hi! We couldn't deliver order {awb} due to an address issue. "
            "Please share your updated address, landmark, and 6-digit pincode."
        )
    if reason_code == "NOT_ORDERED":
        return f"Hi! Delivery for order {awb} was marked 'not ordered'. Did you place this order? Reply Yes or No."
    if reason_code == "REFUSED":
        return (
            f"Hi! Order {awb} was marked as refused. "
            "Would you like to reschedule delivery or confirm cancellation (RTO)?"
        )
    return (
        f"Hi! We couldn't reach you for order {awb}. "
        "Which day and slot (morning, afternoon, or evening) works best for a re-attempt?"
    )


def handle_customer_turn(
    *,
    reason_code: str,
    customer_text: str,
    language: str = "en",
) -> dict[str, Any]:
    """Return redacted text, next reply, and a strictly allowlisted TMS action."""
    redacted = mask_pii(customer_text)

    # 1. Hard STOP opt-out takes priority over every branch.
    if is_opt_out(customer_text):
        return {
            "redacted_text": redacted,
            "language": language,
            "action": "opt_out",
            "payload": {},
            "reply": "You have been opted out of further messages for this shipment. Thank you.",
        }

    detected_lang = detect_language(customer_text, default=language)
    lower = customer_text.lower()

    # 2. Branch logic with strict allowlist.
    action = "none"
    payload: dict[str, Any] = {}
    reply = "Thanks for your message. Could you confirm your preferred delivery slot (morning, afternoon, or evening)?"

    if reason_code == "ADDRESS_ISSUE":
        pin_match = PINCODE_RE.search(customer_text)
        if pin_match:
            action = "address_update"
            payload = {"raw_address": redacted, "pincode": pin_match.group(1)}
            reply = (
                f"Got it — I'll check serviceability for pincode {pin_match.group(1)} "
                "and update your delivery address."
            )
        else:
            reply = (
                "Please include your 6-digit pincode along with your updated address "
                "so we can verify serviceability."
            )

    elif reason_code == "CUSTOMER_NOT_REACHABLE":
        for slot in SLOT_WORDS:
            if slot in lower:
                action = "reattempt"
                payload = {"slot": slot}
                reply = f"Great! I'll schedule a delivery re-attempt for the {slot} slot."
                break

    elif reason_code == "NOT_ORDERED":
        if any(w in lower for w in ("no", "nahi", "didn't", "did not", "fake", "not mine")):
            action = "rto"
            payload = {"reason": "customer_denied_order"}
            reply = "Understood. I've marked this shipment for return (RTO). No further attempts will be made."
        elif any(w in lower for w in ("yes", "haan", "mine", "ordered")):
            reply = "Thanks for confirming! Which slot (morning, afternoon, or evening) works best for redelivery?"

    elif reason_code == "REFUSED":
        if any(w in lower for w in ("cancel", "rto", "don't want", "dont want", "nahi chahiye")):
            action = "rto"
            payload = {"reason": "customer_refused"}
            reply = "Understood. I've confirmed cancellation (RTO) for this order. Thank you for letting us know."
        elif any(w in lower for w in ("prepaid", "online", "upi")):
            action = "prepaid_switch"
            payload = {"mode": "prepaid"}
            reply = "Sure — I've recorded your request to switch this order to prepaid."
        elif any(w in lower for w in ("reschedule", "try again", *SLOT_WORDS)):
            slot = next((s for s in SLOT_WORDS if s in lower), "morning")
            action = "reattempt"
            payload = {"slot": slot}
            reply = f"Got it — I'll reschedule your delivery for the {slot} slot."

    # 3. Fallback for dirty/non-enum TMS reason codes when an explicit slot is given.
    if action == "none" and reason_code not in {"ADDRESS_ISSUE", "NOT_ORDERED", "REFUSED"}:
        for slot in SLOT_WORDS:
            if slot in lower:
                action = "reattempt"
                payload = {"slot": slot}
                reply = f"Great! I'll schedule a delivery re-attempt for the {slot} slot."
                break

    assert action in ALLOWED_ACTIONS, f"Disallowed action: {action}"
    return {
        "redacted_text": redacted,
        "language": detected_lang,
        "action": action,
        "payload": payload,
        "reply": enforce_safe_reply(reply),
    }