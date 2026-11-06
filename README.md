# TraceGuard: Incident Investigation System

TraceGuard is a resilient, deterministic incident investigation service built to reconstruct the financial state of e-commerce orders, detect discrepancies and anomalies, and provide explanations supported by real event evidence.

---

## 1. Quick Start & Execution

### Prerequisites
- Python 3.11+ (Python 3.14 used and tested)
- Standard library only (no external dependencies required, zero paid APIs)

### Running an Investigation
Run the CLI using the assessment command format:

```bash
# Standard Investigation (Illustrative order O-201 from the assessment specification)
python run.py --events data/events.jsonl --tenant T1 --order O-201 --question "Was this order paid?"
```

#### Example Output: Normal Investigation (`O-201`)
```json
{
  "status": "PAID",
  "captured_cents": 12900,
  "refunded_cents": 0,
  "net_paid_cents": 12900,
  "anomalies": [],
  "evidence_event_ids": [
    "order-1",
    "pay-1",
    "pay-2"
  ],
  "explanation": "Order was created for 12900 USD (evidence: order-1). Attempt A1 failed (evidence: pay-1). Attempt A2 was captured for 12900 USD with capture ID cap-1 (evidence: pay-2). Final reconciled financial status is PAID.",
  "confidence": "HIGH"
}
```

### Additional Verification Commands

#### Adversarial Prompt Injection Defense (`O-INJECT-1`)
Tests resilience against an adversarial support note attempting to override financial state to `REFUNDED`:
```bash
python run.py --events data/events.jsonl --tenant T1 --order O-INJECT-1 --question "Was this order refunded?"
```
*(Result: The note is isolated; financial status remains strictly `PAID` with 5000 cents captured, and the note's event ID is omitted from financial evidence.)*

#### Integrity Error / Over-Capture Anomaly (`O-ERR-OVERCAP`)
Tests detection of total captured cents exceeding the expected order amount:
```bash
python run.py --events data/events.jsonl --tenant T1 --order O-ERR-OVERCAP
```
*(Result: Returns status `UNKNOWN`, captured/refunded/net totals as `null`, and logs an anomaly explaining that captured cents exceed the expected amount.)*

---

## 2. Core Architecture & Guiding Principles

1. **Deterministic Financial Truth**:
   All financial calculations, status decisions, and deduplications are computed using rule-based Python logic. A language model is never treated as the source of financial truth.
2. **Tenant Isolation**:
   Order IDs are scoped by `tenant_id` and are not globally unique. Events from one tenant are strictly partitioned and never leak or combine with another tenant's records, even when order identifiers match.
3. **Strict Source Validation**:
   Only authoritative sources may emit specific events:
   - `ORDER_CREATED`: `checkout`
   - `PAYMENT_FAILED`, `PAYMENT_CAPTURED`, `REFUND_ISSUED`, `CHARGEBACK_OPENED`: `payments`
   - `NOTE`: `support`
4. **Adversarial & Prompt Injection Immunity**:
   Support notes are strictly isolated from financial state. Notes claiming payment success, overrides, or prompt injection instructions have **zero** impact on financial status, monetary totals, or financial evidence IDs.
5. **Preserved Parse Errors & Unreliable Evidence Handling**:
   Malformed lines and schema validation failures are never silently discarded; they are captured as `ParseError` objects. If relevant to an order's financial records, the status resolves to `UNKNOWN` with monetary amounts set to `null`.
6. **Tool Fault Tolerance & Bounded Retries**:
   The three exposed tool interfaces (`get_order`, `get_payment_events`, `get_support_notes`) implement bounded retries (maximum 2 retries with backoff) and graceful fallbacks, preventing unhandled crashes or infinite loops.

---

## 3. Financial Status Decision Order

Reconciliation follows the exact 8-step precedence order specified in the assessment:

| Precedence | Condition | Result |
| :---: | :--- | :--- |
| **1** | Integrity failure, malformed financial records, currency mismatch, over-capture, or missing essential order evidence | `UNKNOWN` |
| **2** | Valid open chargeback on the order | `DISPUTED` |
| **3** | No captures, with verified payment failure evidence | `UNPAID` |
| **4** | Refunded amount equals captured amount, both greater than zero | `REFUNDED` |
| **5** | Refunded amount is positive and less than captured amount | `PARTIALLY_REFUNDED` |
| **6** | Captured amount equals expected order amount | `PAID` |
| **7** | Captured amount is positive but less than expected amount | `PARTIALLY_PAID` |
| **8** | No rule above can be established | `UNKNOWN` |

> **Note on Open Chargebacks**: An open chargeback changes the order status to `DISPUTED`, but preserves the actual captured, refunded, and net paid monetary totals.

---

## 4. Confidence Levels & `null` Financial Totals

### Reliable Totals vs. `null`
When financial totals cannot be established reliably (such as in `UNKNOWN` cases caused by missing order records, schema parse failures, over-captures, or contradictory records), `captured_cents`, `refunded_cents`, and `net_paid_cents` are reported as `null` rather than a misleading `0`.

### Confidence Assignment
- **`HIGH`**: Assigned when status is definitively determined (`PAID`, `UNPAID`, `REFUNDED`, `PARTIALLY_PAID`, `PARTIALLY_REFUNDED`, `DISPUTED`) without anomalies, integrity violations, tool failures, or parse errors.
- **`MEDIUM`**: Assigned when a valid status is determined, but non-fatal warnings or tool transient retries were encountered during investigation.
- **`LOW`**: Assigned whenever the financial status is `UNKNOWN`, or when fatal integrity errors, over-captures, currency mismatches, missing essential order records, or parse errors compromise financial truth.

---

## 5. Dataset Coverage (`data/events.jsonl`)

The repository includes a curated dataset at `data/events.jsonl` containing **105 events** (exceeding the 100-event assessment requirement). It covers:
- **Assessment Baseline**: Order `O-201` with failed attempt A1, successful attempt A2, and an identical duplicate capture.
- **Precedence Scenarios**: Fully paid orders, split captures across multiple payments, verified unpaid orders, fully refunded orders, partial refunds, and open chargebacks (`DISPUTED`).
- **Tenant Isolation**: Interleaved events across tenants `T1`, `T2`, and `T3` with colliding order identifiers.
- **Adversarial Cases**: Support notes containing prompt injection attacks (`O-INJECT-1`).
- **Integrity & Anomaly Edge Cases**: Over-captures (`O-ERR-OVERCAP`), reused capture IDs (`O-ERR-REUSECAP`), refunds exceeding capture amounts (`O-ERR-EXCREF`), and unauthorized event sources (`O-ERR-BADSRC`).

---

## 6. Running the Automated Test Suite

TraceGuard includes **39 automated tests** covering unit tests, failure injection, prompt injection security, conflict handling, and metamorphic/property-based invariants.

Run all tests:
```bash
python -m unittest discover tests
```

### Test Suite Structure
- `tests/test_reconciliation.py` (8 tests): Precedence rules (`PAID`, `UNPAID`, `PARTIALLY_PAID`, `REFUNDED`, `PARTIALLY_REFUNDED`, `DISPUTED`).
- `tests/test_anomalies.py` (12 tests): Duplicate deduplication, substantive conflicts, reused transaction IDs, over-captures, currency mismatches, parse error retention, and strict non-boolean integer amount checks.
- `tests/test_security.py` (3 tests): Cross-tenant isolation and adversarial prompt injection immunity.
- `tests/test_tools_retry.py` (3 tests): Tool simulated transient failures, bounded retries, and retry exhaustion fallbacks.
- `tests/test_metamorphic.py` (4 tests): Metamorphic properties (arrival permutation invariance, duplicate invariance, note independence, tenant isolation invariance).
- `tests/test_conflict_handling.py` (9 tests): End-to-end workflow conflict detection, non-discarding tool calls, and duplicate explanation regression tests.

---

## 7. Submission Documentation

In addition to this README, see the following companion documents:
- **`DECISIONS.md`**: Answers to the seven required engineering questions regarding assumptions, LLM boundaries, `UNKNOWN` criteria, verified bug fixes, scaling bottlenecks at 1M events/day, and future improvements.
- **`AI_USAGE.md`**: Transparent disclosure of AI tool usage, accepted suggestions, and rejected/corrected architectural approaches.
