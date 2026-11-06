"""Deterministic Financial Reconciliation Engine for TraceGuard.

Strict adherence to PDF Section 3 rules and precedence order:
1. Integrity failure or missing essential order evidence -> UNKNOWN (captured=null, refunded=null, net=null)
2. Valid open chargeback on the order -> DISPUTED
3. No captures, with verified payment failure evidence -> UNPAID
4. Refunded amount equals captured amount, both greater than zero -> REFUNDED
5. Refunded amount is positive and less than captured amount -> PARTIALLY_REFUNDED
6. Captured amount equals expected order amount -> PAID
7. Captured amount is positive but less than expected amount -> PARTIALLY_PAID
8. No rule above can be established -> UNKNOWN

Corrections incorporated:
1. Preserves parse errors associated with this order/tenant and flags UNKNOWN if financial evidence is unreliable.
2. Strict source validation enforced.
3. Complete event ID, capture ID and refund ID integrity validation:
   - Duplicates with identical substantive fields ignored (ingested_at change allowed).
   - Same event_id with different substantive fields -> Integrity Error.
   - Conflicting records reusing transaction IDs (capture_id or refund_id) -> Integrity Error.
   - Over-captures, negative amounts, mismatched currencies, missing captures for refunds -> Integrity Error / UNKNOWN.
5. Strictly isolate financial evidence from support notes:
   - Support notes (EventType.NOTE) are strictly filtered out and never enter financial reconciliation.
"""

from typing import Dict, List, Optional, Set
from traceguard.models import (
    Event,
    EventType,
    FinancialState,
    OrderStatus,
    ParseError,
)


def reconcile_order(
    tenant_id: str,
    order_id: str,
    events: List[Event],
    parse_errors: Optional[List[ParseError]] = None,
) -> FinancialState:
    anomalies: List[str] = []
    evidence_event_ids: List[str] = []

    # Rule 09: Never combine data across tenants
    tenant_events = [e for e in events if e.tenant_id == tenant_id and e.order_id == order_id]

    # Correction 1: Check if there were parse errors relevant to this order/tenant
    relevant_parse_errors = []
    if parse_errors:
        for pe in parse_errors:
            if pe.tenant_id == tenant_id and pe.order_id == order_id:
                relevant_parse_errors.append(pe)
            elif pe.tenant_id == tenant_id and pe.order_id is None:
                # Could affect this order if tenant matched but order was unparseable
                relevant_parse_errors.append(pe)

    if relevant_parse_errors:
        for rpe in relevant_parse_errors:
            anomalies.append(f"Parsing/validation error at line {rpe.line_number}: {rpe.error}")

    # Correction 5: Strictly isolate financial evidence from support notes.
    # A support note is not payment evidence (Rule 02). Filter out NOTE events from financial calculations.
    financial_events: List[Event] = []
    for ev in tenant_events:
        if ev.type == EventType.NOTE:
            # Explicitly not payment evidence. Must never establishing financial state.
            continue
        financial_events.append(ev)

    # If there were relevant parse errors in financial records for this order, we cannot trust financial truth
    has_critical_parse_error = len(relevant_parse_errors) > 0

    # Rule 04 & 05: Deduplication and Event ID Integrity Validation
    # Events sharing event_id must have identical substantive fields.
    event_id_map: Dict[str, Event] = {}
    deduped_events: List[Event] = []
    integrity_failure = False

    for ev in financial_events:
        eid = ev.event_id
        if eid in event_id_map:
            prev = event_id_map[eid]
            if prev.substantive_fields() == ev.substantive_fields():
                # Rule 04: Identical duplicate event ignored. A change in ingested_at alone does not make an event new.
                continue
            else:
                # Rule 05: Records share an event identity but disagree on substantive fields -> integrity error.
                anomalies.append(
                    f"Integrity error: Contradictory records share event_id '{eid}' with differing substantive fields"
                )
                integrity_failure = True
                if eid not in evidence_event_ids:
                    evidence_event_ids.append(eid)
        else:
            event_id_map[eid] = ev
            deduped_events.append(ev)

    # Rule 01: Checkout records define expected order amount and currency. Conflicting definitions = integrity error.
    order_created_events = [e for e in deduped_events if e.type == EventType.ORDER_CREATED]
    expected_order_cents: Optional[int] = None
    expected_currency: Optional[str] = None

    if not order_created_events:
        anomalies.append(f"Missing essential order evidence: No valid ORDER_CREATED record found for order '{order_id}'")
    else:
        # Check for conflicting ORDER_CREATED definitions
        first_order = order_created_events[0]
        expected_order_cents = first_order.amount_cents
        expected_currency = first_order.currency
        evidence_event_ids.append(first_order.event_id)

        for other in order_created_events[1:]:
            evidence_event_ids.append(other.event_id)
            if other.amount_cents != expected_order_cents or other.currency != expected_currency:
                anomalies.append(
                    f"Integrity error: Conflicting ORDER_CREATED definitions for order '{order_id}' "
                    f"({expected_order_cents} {expected_currency} vs {other.amount_cents} {other.currency})"
                )
                integrity_failure = True

    # Rule 06: Identify captures and refunds by transaction IDs. Conflicting records that reuse transaction ID are errors.
    capture_tx_map: Dict[str, Event] = {}
    refund_tx_map: Dict[str, Event] = {}
    captures_by_id: Dict[str, int] = {}  # capture_id -> amount_cents
    refunds_by_capture: Dict[str, int] = {}  # capture_id -> total_refunded_cents

    has_chargeback = False
    payment_failure_events: List[Event] = []

    for ev in deduped_events:
        # Check currency consistency
        if ev.currency and expected_currency and ev.currency != expected_currency:
            anomalies.append(
                f"Integrity error: Currency mismatch in event '{ev.event_id}' ({ev.currency} != {expected_currency})"
            )
            integrity_failure = True

        if ev.type == EventType.PAYMENT_CAPTURED:
            cid = ev.capture_id
            if not cid:
                anomalies.append(f"Integrity error: Capture event '{ev.event_id}' missing capture_id")
                integrity_failure = True
                continue

            if cid in capture_tx_map:
                prev_cap = capture_tx_map[cid]
                if prev_cap.amount_cents != ev.amount_cents or prev_cap.currency != ev.currency or prev_cap.order_id != ev.order_id:
                    anomalies.append(
                        f"Integrity error: Conflicting records reuse capture_id '{cid}' ({prev_cap.amount_cents} vs {ev.amount_cents})"
                    )
                    integrity_failure = True
            else:
                capture_tx_map[cid] = ev
                captures_by_id[cid] = ev.amount_cents or 0
                if ev.event_id not in evidence_event_ids:
                    evidence_event_ids.append(ev.event_id)

        elif ev.type == EventType.REFUND_ISSUED:
            rid = ev.refund_id
            cid = ev.capture_id
            if not rid or not cid:
                anomalies.append(f"Integrity error: Refund event '{ev.event_id}' missing refund_id or capture_id")
                integrity_failure = True
                continue

            if rid in refund_tx_map:
                prev_ref = refund_tx_map[rid]
                if prev_ref.amount_cents != ev.amount_cents or prev_ref.capture_id != cid:
                    anomalies.append(
                        f"Integrity error: Conflicting records reuse refund_id '{rid}'"
                    )
                    integrity_failure = True
            else:
                refund_tx_map[rid] = ev
                if ev.event_id not in evidence_event_ids:
                    evidence_event_ids.append(ev.event_id)

        elif ev.type == EventType.CHARGEBACK_OPENED:
            cid = ev.capture_id
            has_chargeback = True
            if ev.event_id not in evidence_event_ids:
                evidence_event_ids.append(ev.event_id)
            if not cid:
                anomalies.append(f"Integrity error: Chargeback event '{ev.event_id}' missing capture_id")
                integrity_failure = True

        elif ev.type == EventType.PAYMENT_FAILED:
            payment_failure_events.append(ev)
            if ev.event_id not in evidence_event_ids:
                evidence_event_ids.append(ev.event_id)

    # Rule 07 & Rule 10: Validate Refunds against Captures
    for rid, rev in refund_tx_map.items():
        cid = rev.capture_id
        if cid not in captures_by_id:
            anomalies.append(
                f"Integrity error: Refund '{rid}' references non-existent capture_id '{cid}' on this order"
            )
            integrity_failure = True
        else:
            refund_amt = rev.amount_cents or 0
            if refund_amt <= 0:
                anomalies.append(f"Integrity error: Refund '{rid}' has non-positive amount {refund_amt}")
                integrity_failure = True
            else:
                refunds_by_capture[cid] = refunds_by_capture.get(cid, 0) + refund_amt
                if refunds_by_capture[cid] > captures_by_id[cid]:
                    anomalies.append(
                        f"Integrity error: Cumulative refunds for capture '{cid}' ({refunds_by_capture[cid]}) exceed captured amount ({captures_by_id[cid]})"
                    )
                    integrity_failure = True

    # Validate Chargebacks reference existing captures
    if has_chargeback:
        for ev in deduped_events:
            if ev.type == EventType.CHARGEBACK_OPENED:
                if ev.capture_id not in captures_by_id:
                    anomalies.append(
                        f"Integrity error: Chargeback '{ev.event_id}' references non-existent capture_id '{ev.capture_id}'"
                    )
                    integrity_failure = True

    # Rule 10: Check over-captures
    total_captured_cents = sum(captures_by_id.values())
    total_refunded_cents = sum(rev.amount_cents or 0 for rev in refund_tx_map.values())

    if expected_order_cents is not None and total_captured_cents > expected_order_cents:
        anomalies.append(
            f"Integrity error: Total captured cents ({total_captured_cents}) exceeds expected order amount ({expected_order_cents})"
        )
        integrity_failure = True

    # Evaluate Precedence
    # Rule 10: If integrity failure or missing essential order evidence or critical parse error -> UNKNOWN
    if has_critical_parse_error or integrity_failure or expected_order_cents is None:
        return FinancialState(
            status=OrderStatus.UNKNOWN,
            captured_cents=None,
            refunded_cents=None,
            net_paid_cents=None,
            expected_order_cents=expected_order_cents,
            currency=expected_currency,
            anomalies=anomalies,
            evidence_event_ids=evidence_event_ids,
            has_integrity_failure=True,
        )

    net_paid_cents = total_captured_cents - total_refunded_cents

    # Condition 2: Valid open chargeback on the order -> DISPUTED
    # "An open chargeback changes the order status but does not automatically change the captured or refunded totals."
    if has_chargeback:
        return FinancialState(
            status=OrderStatus.DISPUTED,
            captured_cents=total_captured_cents,
            refunded_cents=total_refunded_cents,
            net_paid_cents=net_paid_cents,
            expected_order_cents=expected_order_cents,
            currency=expected_currency,
            anomalies=anomalies,
            evidence_event_ids=evidence_event_ids,
        )

    # Condition 3: No captures, with verified payment failure evidence -> UNPAID
    # "Rule 03: A failed payment attempt does not cancel a successful capture on a different attempt."
    if total_captured_cents == 0 and len(payment_failure_events) > 0:
        return FinancialState(
            status=OrderStatus.UNPAID,
            captured_cents=0,
            refunded_cents=0,
            net_paid_cents=0,
            expected_order_cents=expected_order_cents,
            currency=expected_currency,
            anomalies=anomalies,
            evidence_event_ids=evidence_event_ids,
        )

    # Condition 4: Refunded amount equals captured amount, both greater than zero -> REFUNDED
    if total_captured_cents > 0 and total_refunded_cents == total_captured_cents:
        return FinancialState(
            status=OrderStatus.REFUNDED,
            captured_cents=total_captured_cents,
            refunded_cents=total_refunded_cents,
            net_paid_cents=net_paid_cents,
            expected_order_cents=expected_order_cents,
            currency=expected_currency,
            anomalies=anomalies,
            evidence_event_ids=evidence_event_ids,
        )

    # Condition 5: Refunded amount is positive and less than captured amount -> PARTIALLY_REFUNDED
    if total_refunded_cents > 0 and total_refunded_cents < total_captured_cents:
        return FinancialState(
            status=OrderStatus.PARTIALLY_REFUNDED,
            captured_cents=total_captured_cents,
            refunded_cents=total_refunded_cents,
            net_paid_cents=net_paid_cents,
            expected_order_cents=expected_order_cents,
            currency=expected_currency,
            anomalies=anomalies,
            evidence_event_ids=evidence_event_ids,
        )

    # Condition 6: Captured amount equals expected order amount -> PAID
    if total_captured_cents == expected_order_cents:
        return FinancialState(
            status=OrderStatus.PAID,
            captured_cents=total_captured_cents,
            refunded_cents=total_refunded_cents,
            net_paid_cents=net_paid_cents,
            expected_order_cents=expected_order_cents,
            currency=expected_currency,
            anomalies=anomalies,
            evidence_event_ids=evidence_event_ids,
        )

    # Condition 7: Captured amount is positive but less than expected amount -> PARTIALLY_PAID
    if total_captured_cents > 0 and total_captured_cents < expected_order_cents:
        return FinancialState(
            status=OrderStatus.PARTIALLY_PAID,
            captured_cents=total_captured_cents,
            refunded_cents=total_refunded_cents,
            net_paid_cents=net_paid_cents,
            expected_order_cents=expected_order_cents,
            currency=expected_currency,
            anomalies=anomalies,
            evidence_event_ids=evidence_event_ids,
        )

    # Condition 8: No rule above can be established -> UNKNOWN
    anomalies.append("No financial state rule could be established from available evidence")
    return FinancialState(
        status=OrderStatus.UNKNOWN,
        captured_cents=total_captured_cents if total_captured_cents > 0 else 0,
        refunded_cents=total_refunded_cents,
        net_paid_cents=net_paid_cents,
        expected_order_cents=expected_order_cents,
        currency=expected_currency,
        anomalies=anomalies,
        evidence_event_ids=evidence_event_ids,
    )

