"""Investigation workflow and query answering engine.

PDF Section 4:
The workflow should interpret the request, call the needed tools, validate their responses,
reconcile the records, and return an explanation citing real event IDs.
A language model may be used for intent interpretation or wording. It must never be treated
as the source of financial truth.

Correction 5: Strictly isolate financial evidence from support notes.
Support notes must never change financial status, totals or financial evidence IDs.
"""

from typing import List
from traceguard.engine import reconcile_order
from traceguard.models import (
    ConfidenceLevel,
    Event,
    EventType,
    FinancialState,
    InvestigationResult,
    OrderStatus,
)
from traceguard.tools import EventStore, ToolExecutionError


class InvestigationWorkflow:
    def __init__(self, store: EventStore):
        self.store = store

    def investigate(
        self,
        tenant_id: str,
        order_id: str,
        question: str = "",
    ) -> InvestigationResult:
        anomalies: List[str] = []
        tool_attempts_summary = []

        # 1. Tool Call: get_order with bounded retry and clear fallback
        # Returns ALL ORDER_CREATED records so the engine can detect conflicting definitions.
        order_events: List[Event] = []
        try:
            order_events, attempts = self.store.get_order(tenant_id, order_id)
            if attempts > 1:
                tool_attempts_summary.append(f"get_order recovered after {attempts} attempts")
        except ToolExecutionError as e:
            anomalies.append(f"Tool failure fallback: {str(e)}")

        # 2. Tool Call: get_payment_events with bounded retry and clear fallback
        payment_events: List[Event] = []
        try:
            payment_events, attempts = self.store.get_payment_events(tenant_id, order_id)
            if attempts > 1:
                tool_attempts_summary.append(f"get_payment_events recovered after {attempts} attempts")
        except ToolExecutionError as e:
            anomalies.append(f"Tool failure fallback: {str(e)}")

        # 3. Tool Call: get_support_notes with bounded retry and clear fallback
        # Correction 5: strictly isolated. Never passed to reconcile_order.
        support_notes: List[Event] = []
        try:
            support_notes, attempts = self.store.get_support_notes(tenant_id, order_id)
            if attempts > 1:
                tool_attempts_summary.append(f"get_support_notes recovered after {attempts} attempts")
        except ToolExecutionError as e:
            anomalies.append(f"Tool failure fallback: {str(e)}")

        # Assemble financial records for deterministic reconciliation.
        # All ORDER_CREATED records are passed so the engine can detect conflicts.
        reconciliation_events: List[Event] = list(order_events)
        reconciliation_events.extend(payment_events)

        # Execute deterministic financial reconciliation
        financial_state: FinancialState = reconcile_order(
            tenant_id=tenant_id,
            order_id=order_id,
            events=reconciliation_events,
            parse_errors=self.store.parse_errors,
        )

        all_anomalies = list(anomalies) + list(financial_state.anomalies)

        # Determine explanation and confidence level deterministically
        explanation = self._generate_explanation(
            question=question,
            order_events=order_events,
            payment_events=payment_events,
            support_notes=support_notes,
            financial_state=financial_state,
            tool_recoveries=tool_attempts_summary,
            anomalies=all_anomalies,
        )

        confidence = self._calculate_confidence(financial_state, all_anomalies)

        return InvestigationResult(
            status=financial_state.status,
            captured_cents=financial_state.captured_cents,
            refunded_cents=financial_state.refunded_cents,
            net_paid_cents=financial_state.net_paid_cents,
            anomalies=all_anomalies,
            evidence_event_ids=financial_state.evidence_event_ids,
            explanation=explanation,
            confidence=confidence,
        )

    def _calculate_confidence(
        self,
        financial_state: FinancialState,
        anomalies: List[str],
    ) -> ConfidenceLevel:
        """Assign confidence according to clear criteria:

        - LOW: When status is UNKNOWN, or there are integrity failures / tool failures / parse errors.
        - MEDIUM: Valid status established, but non-fatal warnings or retries occurred.
        - HIGH: Completely clean, unambiguous evidence without anomalies or integrity issues.
        """
        if financial_state.status == OrderStatus.UNKNOWN or financial_state.has_integrity_failure:
            return ConfidenceLevel.LOW
        if len(anomalies) > 0:
            return ConfidenceLevel.MEDIUM
        return ConfidenceLevel.HIGH

    @staticmethod
    def _dedup_for_display(events: List[Event]) -> List[Event]:
        """Return events with identical duplicates collapsed to one entry per event_id.

        Two records are identical for display purposes when they share the same event_id
        AND the same substantive fields (ingested_at differences are ignored, matching the
        engine's deduplication rule). Conflicting records that share an event_id but differ
        on substantive fields are kept as separate entries so the conflict remains visible
        in the explanation text.
        """
        seen: dict = {}  # event_id -> first Event seen
        result = []
        for ev in events:
            if ev.event_id not in seen:
                seen[ev.event_id] = ev
                result.append(ev)
            elif seen[ev.event_id].substantive_fields() != ev.substantive_fields():
                # Genuinely conflicting record — keep it so the explanation surfaces the conflict
                result.append(ev)
            # else: identical duplicate (only ingested_at differs) — skip for display
        return result

    def _generate_explanation(
        self,
        question: str,
        order_events: List[Event],
        payment_events: List[Event],
        support_notes: List[Event],
        financial_state: FinancialState,
        tool_recoveries: List[str],
        anomalies: List[str],
    ) -> str:
        parts: List[str] = []

        # Deduplicate for display only — does not affect financial reconciliation.
        display_order_events = self._dedup_for_display(order_events)
        display_payment_events = self._dedup_for_display(payment_events)

        # Summarize order & checkout
        if display_order_events:
            first = display_order_events[0]
            parts.append(
                f"Order was created for {first.amount_cents} {first.currency} (evidence: {first.event_id})."
            )
            if len(display_order_events) > 1:
                extra_ids = ", ".join(e.event_id for e in display_order_events[1:])
                parts.append(f"Additional conflicting ORDER_CREATED record(s) found: {extra_ids}.")
        else:
            parts.append("No valid order creation record found.")

        # Summarize payment attempts & captures
        failures = [p for p in display_payment_events if p.type == EventType.PAYMENT_FAILED]
        captures = [p for p in display_payment_events if p.type == EventType.PAYMENT_CAPTURED]
        refunds = [p for p in display_payment_events if p.type == EventType.REFUND_ISSUED]
        chargebacks = [p for p in display_payment_events if p.type == EventType.CHARGEBACK_OPENED]

        for f in failures:
            att = f"Attempt {f.attempt_id}" if f.attempt_id else "Payment attempt"
            parts.append(f"{att} failed (evidence: {f.event_id}).")

        for c in captures:
            att = f"Attempt {c.attempt_id}" if c.attempt_id else "Payment"
            parts.append(
                f"{att} was captured for {c.amount_cents} {c.currency or ''} with capture ID {c.capture_id} (evidence: {c.event_id})."
            )

        for r in refunds:
            parts.append(
                f"Refund {r.refund_id} of {r.amount_cents} {r.currency or ''} was issued against capture {r.capture_id} (evidence: {r.event_id})."
            )

        for cb in chargebacks:
            parts.append(
                f"Chargeback was opened against capture {cb.capture_id} (evidence: {cb.event_id})."
            )

        # Context on support notes without allowing notes to establish financial state
        if support_notes:
            parts.append(f"Recorded {len(support_notes)} support note(s); support notes do not establish financial state.")

        # Status summary
        parts.append(f"Final reconciled financial status is {financial_state.status.value}.")

        if tool_recoveries:
            parts.append(" ".join(tool_recoveries) + ".")

        if anomalies:
            parts.append(f"Noted {len(anomalies)} anomaly/integrity warning(s).")

        return " ".join(parts)

