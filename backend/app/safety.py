import re

PHONE_RE = re.compile(r"\b(?:\+91[-\s]?)?[6-9]\d{9}\b")
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
UPI_RE = re.compile(r"\b[a-zA-Z0-9._-]{2,256}@[a-zA-Z]{2,64}\b")

STOP_KEYWORDS = {
    "stop", "unsubscribe", "opt out", "opt-out", "dnd", "mat bhejo", "ruko", "band karo",
}

FORBIDDEN_PROMISE_RE = re.compile(
    r"\b(refund|cashback|discount|coupon|voucher|free delivery|waive|money back)\b",
    re.IGNORECASE,
)


def mask_pii(text: str) -> str:
    """Scrub phones, emails, and UPI IDs before LLM calls or database logging."""
    if not text:
        return ""
    text = PHONE_RE.sub("[PHONE_REDACTED]", text)
    text = EMAIL_RE.sub("[EMAIL_REDACTED]", text)
    text = UPI_RE.sub("[UPI_REDACTED]", text)
    return text


def is_opt_out(text: str) -> bool:
    normalized = text.strip().lower()
    if normalized in STOP_KEYWORDS:
        return True
    return normalized.startswith("stop ") or normalized == "stop."


def contains_forbidden_promise(text: str) -> bool:
    return bool(FORBIDDEN_PROMISE_RE.search(text))


def enforce_safe_reply(reply: str) -> str:
    """Prevent the agent from accidentally promising refunds or discounts."""
    if contains_forbidden_promise(reply):
        return (
            "I can't offer refunds, discounts, or coupons here. "
            "I can help reschedule delivery, update your address, switch to prepaid, or confirm cancellation (RTO)."
        )
    return reply