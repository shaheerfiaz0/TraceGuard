# DECISIONS.md - Engineering Decisions

### 01. What is the most dangerous assumption in this problem?
The most dangerous assumption is treating the event ingestion sequence or event arrival time as chronological truth, or assuming that customer support notes and non-payment systems represent valid financial state. In distributed e-commerce architectures, network latency, distributed retries, and out-of-order delivery cause events to arrive out of sequence. Furthermore, customer support notes can contain mistakes, social engineering, or prompt injection attacks. Treating support text as financial evidence or relying on event arrival order rather than deterministic, idempotent reconciliation of authoritative payment events will lead to double-counting, false refunds, or cross-tenant contamination.

### 02. Which part must not depend on an LLM, and why?
The financial reconciliation engine, status decision logic, monetary arithmetic, deduplication, and anomaly detection must **never** depend on an LLM. 
Financial ledgers require zero-tolerance determinism, auditability, and strict mathematical precision. LLMs are non-deterministic, susceptible to hallucination, vulnerable to adversarial prompt injection (e.g. from support notes), and cannot guarantee exact integer arithmetic under subtle edge cases. The LLM's role must be strictly limited to question interpretation or natural language phrasing, while financial truth remains 100% computed by deterministic, rule-based code.

### 03. When is UNKNOWN the right answer?
`UNKNOWN` is the right answer whenever:
1. Essential evidence is missing (e.g. no valid `ORDER_CREATED` event from checkout exists to define the expected order amount and currency).
2. An integrity violation or data corruption occurs (e.g. conflicting order definitions, contradictory records sharing an `event_id`, conflicting records reusing financial transaction IDs like `capture_id` or `refund_id`).
3. Financial constraints are breached (e.g. over-capture where total captured cents exceeds expected order amount, refunds exceeding the captured amount, refunds referencing nonexistent captures, or mismatched currency codes).
4. Relevant financial records fail schema parsing or source validation (e.g. a payment capture record originating from an untrusted source like `support` or containing malformed payload fields).
In all these cases, reporting `UNKNOWN` with `null` financial totals protects the business from acting on corrupted or fraudulent data.

### 04. What was the hardest bug you found, and how did you verify the fix?
The hardest subtle bug was ensuring that duplicate events with different `ingested_at` timestamps (Rule 04) were ignored by the financial calculations while avoiding duplicate duplicate sentences in the generated explanation. Because `get_payment_events` originally fetched raw event rows, an identical capture duplicate appeared twice in the raw event list. 
**Verification**: We updated `tools.py` to index and deduplicate substantive payment events, and verified this fix through `test_01_duplicate_event_with_different_ingested_at_ignored` in `tests/test_anomalies.py` and metamorphic test `test_02_duplicate_invariance` in `tests/test_metamorphic.py`, ensuring that repeated captures with altered ingestion times neither alter financial totals nor duplicate evidence IDs.

### 05. Which approach or AI-generated suggestion did you reject, and why?
We rejected the suggestion to have an LLM or heuristic classifier inspect the text of `NOTE` events to decide whether a support note should update the financial status or override a payment failure. Allowing any parsing of unstructured text to dictate financial status creates a severe prompt injection vulnerability (as demonstrated by the adversarial payload in assessment Section 5). We enforced complete architectural isolation: `NOTE` events are strictly routed to the support interface and completely barred from entering the reconciliation engine.

### 06. What would break first at one million events per day?
At 1,000,000 events per day, scanning linear `.jsonl` files in memory would cause significant latency spikes, memory exhaustion, and CPU thrashing. Specifically:
- **File I/O and Filtering**: In-memory parsing of full JSON lines for every single investigation query would degrade query response times from milliseconds to seconds.
- **Deduplication State**: An in-memory dictionary for deduplication across all events would exhaust RAM.
**Solution at scale**: Transition from flat JSONL streaming to an event-stream architecture (such as Kafka) feeding an append-only event store backed by an indexed database (such as PostgreSQL or Cassandra) partitioned by `(tenant_id, order_id)`. Bounded database indexes would allow fetching all events for an order in sub-millisecond time.

### 07. If you had one more day, what would you improve first?
If given an additional day, the first improvement would be:
1. **Incremental Stream Processing**: Introduce an incremental state reducer using event sourcing / CQRS so that order state is materialized as events arrive rather than recomputed from scratch on every tool query.
2. **Comprehensive OpenTelemetry Instrumentation**: Add distributed tracing with structured spans for every tool call (`get_order`, `get_payment_events`), recording attempt counts, latency histograms, and failure rates to a local Jaeger or OpenTelemetry collector.
3. **Pluggable Local LLM Adapter**: Implement an optional zero-cost local LLM provider interface using `llama.cpp` or `ollama` for natural language question understanding while strictly preserving the deterministic core.

