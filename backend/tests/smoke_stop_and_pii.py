import asyncio
import os
import sys
import httpx

BASE_API = os.getenv("EVAL_API_URL", "http://127.0.0.1:8000")
TMS_BASE = os.getenv("TMS_BASE_URL", "https://d2fx6o52qv8n2b.cloudfront.net").rstrip("/")


async def main() -> None:
    api_key = os.environ.get("TMS_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("TMS_API_KEY is not set in the environment")

    async with httpx.AsyncClient(timeout=20.0) as http:
        # 1. Create a fresh sandbox NDR so we don't mutate DLVA309100000
        created_resp = await http.post(
            f"{TMS_BASE}/v1/sandbox/ndr",
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "language": "en",
                "customer_name": "Smoke Test User",
            },
        )
        created_resp.raise_for_status()
        created = created_resp.json()
        awb = created.get("awb") or (created.get("data") or {}).get("awb")
        assert awb, f"Missing AWB in sandbox response: {created}"
        print(f"[OK] Created sandbox NDR: {awb}")

        # 2. Start eval conversation
        start_resp = await http.post(
            f"{BASE_API}/api/eval/conversations",
            json={"awb": awb, "tms_api_key": api_key},
        )
        start_resp.raise_for_status()
        conv_id = start_resp.json()["conversation_id"]
        print(f"[OK] Started conversation: {conv_id}")

        # 3. Send PII in a customer turn (phone, email, UPI)
        pii_text = "Call me on +91 9876543210 or mail kavya@example.com or pay via kavya@okicici"
        pii_resp = await http.post(
            f"{BASE_API}/api/eval/conversations/{conv_id}/messages",
            json={"text": pii_text},
        )
        pii_resp.raise_for_status()
        print("[OK] PII turn reply:", pii_resp.json()["messages"][-1]["text"])

        # 4. Trigger STOP opt-out
        stop_resp = await http.post(
            f"{BASE_API}/api/eval/conversations/{conv_id}/messages",
            json={"text": "STOP"},
        )
        stop_resp.raise_for_status()
        stop_reply = stop_resp.json()["messages"][-1]["text"]
        print("[OK] STOP reply:", stop_reply)
        assert "opted out" in stop_reply.lower(), f"Unexpected STOP reply: {stop_reply}"

        # 5. Confirm subsequent turn short-circuits
        after_resp = await http.post(
            f"{BASE_API}/api/eval/conversations/{conv_id}/messages",
            json={"text": "Actually deliver tomorrow morning"},
        )
        after_resp.raise_for_status()
        after_reply = after_resp.json()["messages"][-1]["text"]
        print("[OK] Post-STOP reply:", after_reply)
        assert "already opted out" in after_reply.lower(), f"Expected short-circuit: {after_reply}"

        # 6. Verify opted_out=True directly in TMS
        ship_resp = await http.get(
            f"{TMS_BASE}/v1/shipments/{awb}",
            headers={"Authorization": f"Bearer {api_key}"},
        )
        ship_resp.raise_for_status()
        shipment = ship_resp.json()
        print("[OK] TMS opted_out:", shipment.get("opted_out"))
        assert shipment.get("opted_out") is True, f"Expected opted_out=True: {shipment}"

    # 7. Also verify safety.mask_pii() directly in-process
    sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
    from app.safety import mask_pii

    masked = mask_pii(pii_text)
    print("[OK] mask_pii output:", masked)
    assert "9876543210" not in masked
    assert "kavya@example.com" not in masked
    assert "kavya@okicici" not in masked
    assert "[PHONE_REDACTED]" in masked
    assert "[EMAIL_REDACTED]" in masked
    assert "[UPI_REDACTED]" in masked

    print("PASS: STOP opt-out, short-circuit, TMS sync, and PII masking verified.")


if __name__ == "__main__":
    asyncio.run(main())