# Discovery Note: Dellivery NDR Rescue

## 1. Users & Stakeholders
- **Ops Agents & Team Leads:** Handle failed COD deliveries manually; need live NDR queues, filters, transcripts, human takeover/release, manual replies, and reminders.
- **End Customers (D2C Buyers):** Receive WhatsApp-style outreach in English, Hindi, Hinglish, or Tamil to resolve delivery blockers without repeated calls.
- **D2C Brands (2,000+ tenants):** Care about lower RTO rates, brand-safe messaging, and accurate shipment timelines.
- **Automated Evaluators / FDE Reviewers:** Verify `/api/eval/conversations`, `/api/eval/conversations/{id}/messages`, TMS write-backs, safety rules, and live ops console behavior.

## 2. Current Process & Pain Points
- Roughly **18%** of COD orders fail on the first attempt (unreachable customer, wrong address, "not ordered", refused).
- Each RTO costs the brand **₹150–₹200**.
- Manual phone outreach does not scale across 2,000 NDR events or multilingual edge cases, and flaky TMS calls (30 RPM limit, 5xx errors, lost write responses) risk duplicate reschedules.

## 3. Success Metrics
- **RTO Rate:** Reduction in failed attempts converting to RTO vs. baseline.
- **Re-attempt Success:** Share of rescheduled/updated shipments delivered on the next attempt.
- **Ops Console KPIs:** Contacted count, resolved count, rescued %, average time to resolve, takeover count, and pending reminders.
- **Safety & Reliability:** Zero unmasked PII in logs/prompts, 100% `STOP` opt-out compliance, zero duplicate TMS writes under retries.

## 4. Scope & Non-Scope
- **In Scope:**
  - TMS client with rate limiting, retries/backoff, pagination, and idempotency ledger.
  - Multilingual conversation orchestrator (re-attempt slot, address + pincode check, prepaid switch, RTO/refusal close, one reminder).
  - Write-backs and per-shipment timeline updates.
  - Ops console (`/ops` / `frontend/index.html`) with filters, transcript view, takeover/release, manual reply, and reminder scheduling.
  - PII masking, no refund/discount promises, and `STOP` opt-out short-circuiting.
- **Non-Scope (for Round 2):**
  - Full production WhatsApp Business / voice telephony billing integration.
  - Multi-tenant RBAC/SSO and long-term analytics warehouse.

## 5. Risks & Mitigations
- **Flaky TMS / Lost Write Responses:** Mitigated via `Idempotency-Key` ledger, bounded retries/backoff, and read-after-write verification.
- **In-Memory State Resets on Free Hosts:** Mitigated by documenting Postgres/Redis swap-in and keeping eval/seed flows deterministic.
- **Invalid Reschedule Dates:** Enforced IST window (today to +3 days, skipping Sundays).
- **Compliance & Abuse:** Short-circuit on `STOP`, mask PII before storage/replies, and close politely on refusal or abuse.