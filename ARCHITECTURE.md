# Architecture: Dellivery NDR Rescue

## System Diagram

```text
[TMS Sandbox / NDR Events]
        │  (poll / webhook, 30 RPM, retries + Idempotency-Key)
        ▼
[FastAPI Backend: backend/app/main.py]
   ├── /api/eval/*        ──▶ [Orchestrator + Safety (PII mask, STOP guard)]
   ├── /api/ops/*         ──▶ [Takeover, Release, Manual Reply, Metrics]
   ├── /api/reminders/*   ──▶ [IST Scheduler & Opt-Out-Aware Dispatch]
   └── /ops (StaticFiles) ──▶ [Ops Console: frontend/index.html]