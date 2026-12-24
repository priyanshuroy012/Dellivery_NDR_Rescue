# Dellivery NDR Rescue

Multilingual NDR (Non-Delivery Report) rescue agent and Ops Console for **Dellivery**, built for Round 2 of the [India AI Open](https://placement.acciojob.com/aiopen/) (Forward Deployed Engineer · Build). It starts outreach for failed COD shipments, handles customer replies in English, Hindi, Hinglish, and Tamil, performs idempotent write-backs to the TMS sandbox, and exposes a live Ops Console with human takeover and metrics.

## Architecture Overview

- **Backend (`backend/app/main.py`):** FastAPI service implementing the conversation orchestrator, safety guardrails (PII masking, no refund/discount promises, `STOP` opt-out), reminder scheduling, ops endpoints (`/api/ops/*`), eval hooks (`/api/eval/*`), and static mount for the Ops Console.
- **TMS Integration:** Rate-limited client (30 RPM awareness, `Retry-After` / 5xx backoff, pagination) with `Idempotency-Key` write-backs to `https://d2fx6o52qv8n2b.cloudfront.net`.
- **Ops Console (`frontend/index.html`):** Zero-build UI for filtering conversations by reason code or takeover state, inspecting transcripts, taking over/releasing threads, sending manual replies, scheduling 4-hour reminders, and viewing KPIs.
- **Docs:** `docs/discovery.md` and `ARCHITECTURE.md`.

## Quick Start (Local)

1. **Create and activate a virtual environment**
   ```bash
   python -m venv .venv
   # Windows (Git Bash)
   source .venv/Scripts/activate
   # macOS / Linux
   source .venv/bin/activate