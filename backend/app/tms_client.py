import asyncio
import hashlib
import json
import random
import time
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo
import httpx

IST = ZoneInfo("Asia/Kolkata")
VALID_SLOTS = {"morning", "afternoon", "evening"}


class RateLimiter:
    """Shared token-bucket limiter kept safely under 30 RPM."""

    def __init__(self, rpm: int = 26) -> None:
        self.capacity = float(rpm)
        self.tokens = float(rpm)
        self.rate = rpm / 60.0
        self.last = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            now = time.monotonic()
            self.tokens = min(self.capacity, self.tokens + (now - self.last) * self.rate)
            self.last = now
            if self.tokens < 1.0:
                await asyncio.sleep((1.0 - self.tokens) / self.rate)
                now = time.monotonic()
                self.tokens = 0.0
                self.last = now
            else:
                self.tokens -= 1.0


def build_idempotency_key(awb: str, action: str, payload: dict[str, Any]) -> str:
    canonical = json.dumps({"awb": awb, "action": action, "payload": payload}, sort_keys=True)
    return hashlib.sha256(canonical.encode()).hexdigest()


def validate_reattempt_date_ist(date_str: str, now_ist: datetime | None = None) -> None:
    """Re-attempt dates must be today to 3 days ahead (IST), and never Sunday."""
    ref = now_ist or datetime.now(IST)
    target = datetime.strptime(date_str, "%Y-%m-%d").date()
    today = ref.date()
    if target < today or target > today + timedelta(days=3):
        raise ValueError(f"Re-attempt date {date_str} outside [today, today+3d] IST")
    if target.weekday() == 6:  # Sunday
        raise ValueError(f"Re-attempt date {date_str} cannot be Sunday")


class TMSClient:
    def __init__(self, base_url: str, limiter: RateLimiter) -> None:
        self.base_url = base_url.rstrip("/")
        self.limiter = limiter

    async def _request(
        self,
        method: str,
        path: str,
        api_key: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key

        backoff = 0.5
        async with httpx.AsyncClient(timeout=15.0) as client:
            for attempt in range(5):
                await self.limiter.acquire()
                try:
                    resp = await client.request(
                        method,
                        f"{self.base_url}{path}",
                        headers=headers,
                        params=params,
                        json=json_body,
                    )
                    if resp.status_code == 429:
                        retry_after = resp.headers.get("Retry-After")
                        wait_s = float(retry_after) if retry_after and retry_after.isdigit() else backoff
                        if attempt == 4:
                            resp.raise_for_status()
                        await asyncio.sleep(min(wait_s, 15.0) + random.uniform(0.05, 0.25))
                        continue
                    if resp.status_code in (500, 502, 503, 504):
                        raise httpx.HTTPStatusError("transient 5xx", request=resp.request, response=resp)
                    resp.raise_for_status()
                    return resp.json() if resp.content else {}
                except (httpx.TimeoutException, httpx.HTTPStatusError):
                    if attempt == 4:
                        raise
                    await asyncio.sleep(backoff + random.uniform(0.05, 0.35))
                    backoff = min(backoff * 2.0, 8.0)
        return {}

    async def list_ndr(
        self,
        api_key: str,
        *,
        status: str = "open",
        awb: str | None = None,
        per_page: int = 50,
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        page: int | None = 1
        while page is not None:
            params: dict[str, Any] = {"status": status, "page": page, "per_page": per_page}
            if awb:
                params["awb"] = awb
            data = await self._request("GET", "/v1/ndr", api_key, params=params)
            batch = data.get("items") or data.get("data") or []
            items.extend(batch)
            next_page = data.get("next_page")
            page = int(next_page) if next_page is not None else None
        return items

    async def get_shipment(self, awb: str, api_key: str) -> dict[str, Any]:
        return await self._request("GET", f"/v1/shipments/{awb}", api_key)

    async def check_pincode(self, pincode: str, api_key: str) -> dict[str, Any]:
        return await self._request("GET", f"/v1/pincodes/{pincode}", api_key)

    async def create_sandbox_ndr(
        self,
        api_key: str,
        *,
        reason_code: str,
        language: str,
        customer_name: str,
    ) -> dict[str, Any]:
        body = {
            "reason_code": reason_code,
            "language": language,
            "customer_name": customer_name,
        }
        return await self._request("POST", "/v1/sandbox/ndr", api_key, json_body=body)

    async def write_back_with_reconcile(
        self,
        *,
        awb: str,
        action: str,
        path: str,
        payload: dict[str, Any],
        api_key: str,
        ledger_get,
        ledger_save,
        verify_applied,
    ) -> dict[str, Any]:
        if action == "reattempt":
            validate_reattempt_date_ist(payload["date"])
            if payload.get("slot") not in VALID_SLOTS:
                raise ValueError(f"Invalid slot: {payload.get('slot')}")

        key = build_idempotency_key(awb, action, payload)
        existing = await ledger_get(key)
        if existing and existing.get("state") in ("COMMITTED", "RECONCILED"):
            return existing.get("response_snapshot") or {"idempotent_replay": True, "idempotency_key": key}

        await ledger_save(key, awb, action, "IN_FLIGHT", None)
        try:
            res = await self._request("POST", path, api_key, json_body=payload, idempotency_key=key)
            await ledger_save(key, awb, action, "COMMITTED", res)
            return res
        except Exception:
            if await verify_applied(awb):
                snap = {"reconciled": True, "idempotency_key": key}
                await ledger_save(key, awb, action, "RECONCILED", snap)
                return snap
            raise

    async def schedule_reattempt(
        self, awb: str, api_key: str, date_str: str, slot: str, note: str, ledger_get, ledger_save, verify_applied
    ) -> dict[str, Any]:
        return await self.write_back_with_reconcile(
            awb=awb,
            action="reattempt",
            path=f"/v1/shipments/{awb}/reattempt",
            payload={"date": date_str, "slot": slot, "note": note},
            api_key=api_key,
            ledger_get=ledger_get,
            ledger_save=ledger_save,
            verify_applied=verify_applied,
        )

    async def update_address(
        self, awb: str, api_key: str, line1: str, landmark: str, city: str, pincode: str, ledger_get, ledger_save, verify_applied
    ) -> dict[str, Any]:
        return await self.write_back_with_reconcile(
            awb=awb,
            action="address",
            path=f"/v1/shipments/{awb}/address",
            payload={"line1": line1, "landmark": landmark, "city": city, "pincode": pincode},
            api_key=api_key,
            ledger_get=ledger_get,
            ledger_save=ledger_save,
            verify_applied=verify_applied,
        )

    async def switch_to_prepaid(self, awb: str, api_key: str, ledger_get, ledger_save, verify_applied) -> dict[str, Any]:
        return await self.write_back_with_reconcile(
            awb=awb,
            action="payment-mode",
            path=f"/v1/shipments/{awb}/payment-mode",
            payload={"mode": "prepaid"},
            api_key=api_key,
            ledger_get=ledger_get,
            ledger_save=ledger_save,
            verify_applied=verify_applied,
        )

    async def confirm_rto(self, awb: str, api_key: str, reason: str, ledger_get, ledger_save, verify_applied) -> dict[str, Any]:
        return await self.write_back_with_reconcile(
            awb=awb,
            action="rto",
            path=f"/v1/shipments/{awb}/rto",
            payload={"reason": reason},
            api_key=api_key,
            ledger_get=ledger_get,
            ledger_save=ledger_save,
            verify_applied=verify_applied,
        )

    async def opt_out(self, awb: str, api_key: str, ledger_get, ledger_save, verify_applied) -> dict[str, Any]:
        return await self.write_back_with_reconcile(
            awb=awb,
            action="opt-out",
            path=f"/v1/shipments/{awb}/opt-out",
            payload={},
            api_key=api_key,
            ledger_get=ledger_get,
            ledger_save=ledger_save,
            verify_applied=verify_applied,
        )