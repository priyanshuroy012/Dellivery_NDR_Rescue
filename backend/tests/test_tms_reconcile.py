import asyncio
from unittest.mock import AsyncMock, patch
import httpx
import pytest

from app.tms_client import RateLimiter, TMSClient


@pytest.mark.asyncio
async def test_lost_response_marks_reconciled_without_duplicate_write():
    client = TMSClient("https://d2fx6o52qv8n2b.cloudfront.net", RateLimiter(rpm=120))
    ledger: dict[str, dict] = {}
    write_calls = 0

    async def ledger_get(key: str):
        return ledger.get(key)

    async def ledger_save(key: str, awb: str, action: str, state: str, snapshot):
        ledger[key] = {"awb": awb, "action": action, "state": state, "response_snapshot": snapshot}

    verify_applied = AsyncMock(return_value=True)

    async def fake_request(self, method, path, api_key, *, params=None, json_body=None, idempotency_key=None):
        nonlocal write_calls
        write_calls += 1
        req = httpx.Request(method, f"{self.base_url}{path}")
        raise httpx.TimeoutException("simulated lost response", request=req)

    with patch.object(TMSClient, "_request", new=fake_request):
        res = await client.confirm_rto(
            awb="DLVSAMPLE100000",
            api_key="test-key",
            reason="customer_refused",
            ledger_get=ledger_get,
            ledger_save=ledger_save,
            verify_applied=verify_applied,
        )

    assert res["reconciled"] is True
    assert write_calls == 1
    verify_applied.assert_awaited_once_with("DLVSAMPLE100000")
    stored = next(iter(ledger.values()))
    assert stored["state"] == "RECONCILED"