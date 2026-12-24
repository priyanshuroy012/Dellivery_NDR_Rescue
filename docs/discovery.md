# Discovery Note — Dellivery NDR Rescue

## Users & Stakeholders
- **COD Buyers:** Receive WhatsApp-style outreach in English, Hindi, Hinglish, or Tamil.
- **Dellivery Ops & Brand Teams:** Monitor NDR queues, take over risky/abusive threads, review timelines.
- **Engineering / Evaluators:** Verify live `/api/eval/*` hooks, idempotency, safety, and uptime through Jan 31.

## Current Process & Pain
- ~18% of COD orders fail on attempt #1 across 2,000 D2C brands; manual calls do not scale.
- Each RTO costs ₹150–₹200; retries and lost responses risk duplicate reschedules.

## Success Metrics
- RTO rate reduction vs. baseline; re-attempt success rate; contact-to-resolution time.
- TMS write-back duplicate rate (target: 0%), safety violation rate (target: 0%), cost per rescued order.

## Scope & Non-Scope
- **In Scope:** 4 NDR branches, EN/HI/Hinglish/TA flows, PII masking, `STOP` opt-out, idempotent TMS write-back, per-shipment timeline, Ops Console + takeover, env-gated eval hooks.
- **Out of Scope:** Live carrier telephony, unauthenticated admin/reset routes, raw PII in prompts/logs.

## Key Risks & Mitigations
- **Lost TMS write responses:** Pre-commit idempotency key + read-back reconciliation + monotonic versions.
- **Webhook spoofing/IDOR:** HMAC + timestamp checks; scoped `(awb, expiry)` chat tokens; server RBAC.
- **Hosting drift before Jan 31:** Managed Postgres + health-checked deployment + incognito smoke tests.