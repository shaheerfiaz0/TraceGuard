import unittest
from traceguard.engine import reconcile_order
from traceguard.models import Event, EventType, OrderStatus, ParseError
from traceguard.parser import parse_event_line


class TestAnomaliesAndIntegrity(unittest.TestCase):
    def test_01_duplicate_event_with_different_ingested_at_ignored(self):
        # Rule 04: Identical duplicate events must not be counted twice. A change in ingested_at alone does not make an event new.
        events = [
            Event(
                tenant_id="T1", order_id="O-200", event_id="ord-1", source="checkout",
                type=EventType.ORDER_CREATED, occurred_at="2026-11-01T10:00:00Z", ingested_at="2026-11-01T10:00:01Z",
                amount_cents=10000, currency="USD"
            ),
            Event(
                tenant_id="T1", order_id="O-200", event_id="pay-1", source="payments",
                type=EventType.PAYMENT_CAPTURED, occurred_at="2026-11-01T10:05:00Z", ingested_at="2026-11-01T10:05:01Z",
                attempt_id="A-1", capture_id="CAP-1", amount_cents=10000, currency="USD"
            ),
            # Duplicate capture with later ingested_at
            Event(
                tenant_id="T1", order_id="O-200", event_id="pay-1", source="payments",
                type=EventType.PAYMENT_CAPTURED, occurred_at="2026-11-01T10:05:00Z", ingested_at="2026-11-01T10:20:00Z",
                attempt_id="A-1", capture_id="CAP-1", amount_cents=10000, currency="USD"
            ),
        ]
        state = reconcile_order("T1", "O-200", events)
        self.assertEqual(state.status, OrderStatus.PAID)
        self.assertEqual(state.captured_cents, 10000)
        self.assertEqual(state.net_paid_cents, 10000)

    def test_02_same_event_id_with_different_substantive_fields_fails(self):
        # Rule 05: If records share an event identity but disagree on other substantive fields, report an integrity error.
        events = [
            Event(
                tenant_id="T1", order_id="O-201", event_id="ord-1", source="checkout",
                type=EventType.ORDER_CREATED, occurred_at="2026-11-01T10:00:00Z", ingested_at="2026-11-01T10:00:01Z",
                amount_cents=10000, currency="USD"
            ),
            Event(
                tenant_id="T1", order_id="O-201", event_id="pay-1", source="payments",
                type=EventType.PAYMENT_CAPTURED, occurred_at="2026-11-01T10:05:00Z", ingested_at="2026-11-01T10:05:01Z",
                attempt_id="A-1", capture_id="CAP-1", amount_cents=10000, currency="USD"
            ),
            # Conflict on amount for same event_id
            Event(
                tenant_id="T1", order_id="O-201", event_id="pay-1", source="payments",
                type=EventType.PAYMENT_CAPTURED, occurred_at="2026-11-01T10:05:00Z", ingested_at="2026-11-01T10:05:01Z",
                attempt_id="A-1", capture_id="CAP-1", amount_cents=5000, currency="USD"
            ),
        ]
        state = reconcile_order("T1", "O-201", events)
        self.assertEqual(state.status, OrderStatus.UNKNOWN)
        self.assertIsNone(state.captured_cents)
        self.assertTrue(any("differing substantive fields" in a for a in state.anomalies))

    def test_03_conflicting_order_definitions(self):
        # Rule 01: Conflicting order definitions are an integrity error.
        events = [
            Event(
                tenant_id="T1", order_id="O-202", event_id="ord-1", source="checkout",
                type=EventType.ORDER_CREATED, occurred_at="2026-11-01T10:00:00Z", ingested_at="2026-11-01T10:00:01Z",
                amount_cents=10000, currency="USD"
            ),
            Event(
                tenant_id="T1", order_id="O-202", event_id="ord-2", source="checkout",
                type=EventType.ORDER_CREATED, occurred_at="2026-11-01T10:01:00Z", ingested_at="2026-11-01T10:01:01Z",
                amount_cents=12000, currency="USD"
            ),
        ]
        state = reconcile_order("T1", "O-202", events)
        self.assertEqual(state.status, OrderStatus.UNKNOWN)
        self.assertTrue(any("Conflicting ORDER_CREATED" in a for a in state.anomalies))

    def test_04_reused_capture_id_conflict(self):
        # Rule 06: Conflicting records that reuse a financial transaction ID are errors.
        events = [
            Event(
                tenant_id="T1", order_id="O-203", event_id="ord-1", source="checkout",
                type=EventType.ORDER_CREATED, occurred_at="2026-11-01T10:00:00Z", ingested_at="2026-11-01T10:00:01Z",
                amount_cents=10000, currency="USD"
            ),
            Event(
                tenant_id="T1", order_id="O-203", event_id="pay-1", source="payments",
                type=EventType.PAYMENT_CAPTURED, occurred_at="2026-11-01T10:05:00Z", ingested_at="2026-11-01T10:05:01Z",
                attempt_id="A-1", capture_id="CAP-1", amount_cents=5000, currency="USD"
            ),
            Event(
                tenant_id="T1", order_id="O-203", event_id="pay-2", source="payments",
                type=EventType.PAYMENT_CAPTURED, occurred_at="2026-11-01T10:06:00Z", ingested_at="2026-11-01T10:06:01Z",
                attempt_id="A-2", capture_id="CAP-1", amount_cents=4000, currency="USD"  # Reused CAP-1 with different amount
            ),
        ]
        state = reconcile_order("T1", "O-203", events)
        self.assertEqual(state.status, OrderStatus.UNKNOWN)
        self.assertTrue(any("reuse capture_id" in a for a in state.anomalies))

    def test_05_refund_exceeds_capture_amount(self):
        # Rule 07: Each refund must not cause refunds against that capture to exceed its captured amount.
        events = [
            Event(
                tenant_id="T1", order_id="O-204", event_id="ord-1", source="checkout",
                type=EventType.ORDER_CREATED, occurred_at="2026-11-01T10:00:00Z", ingested_at="2026-11-01T10:00:01Z",
                amount_cents=10000, currency="USD"
            ),
            Event(
                tenant_id="T1", order_id="O-204", event_id="pay-1", source="payments",
                type=EventType.PAYMENT_CAPTURED, occurred_at="2026-11-01T10:05:00Z", ingested_at="2026-11-01T10:05:01Z",
                attempt_id="A-1", capture_id="CAP-1", amount_cents=5000, currency="USD"
            ),
            Event(
                tenant_id="T1", order_id="O-204", event_id="ref-1", source="payments",
                type=EventType.REFUND_ISSUED, occurred_at="2026-11-01T11:00:00Z", ingested_at="2026-11-01T11:00:01Z",
                capture_id="CAP-1", refund_id="REF-1", amount_cents=6000, currency="USD"
            ),
        ]
        state = reconcile_order("T1", "O-204", events)
        self.assertEqual(state.status, OrderStatus.UNKNOWN)
        self.assertTrue(any("exceed captured amount" in a for a in state.anomalies))

    def test_06_over_capture_above_expected_order_amount(self):
        # Rule 10: Captures above the expected order amount are invalid and fall under first rule -> UNKNOWN.
        events = [
            Event(
                tenant_id="T1", order_id="O-205", event_id="ord-1", source="checkout",
                type=EventType.ORDER_CREATED, occurred_at="2026-11-01T10:00:00Z", ingested_at="2026-11-01T10:00:01Z",
                amount_cents=5000, currency="USD"
            ),
            Event(
                tenant_id="T1", order_id="O-205", event_id="pay-1", source="payments",
                type=EventType.PAYMENT_CAPTURED, occurred_at="2026-11-01T10:05:00Z", ingested_at="2026-11-01T10:05:01Z",
                attempt_id="A-1", capture_id="CAP-1", amount_cents=7000, currency="USD"
            ),
        ]
        state = reconcile_order("T1", "O-205", events)
        self.assertEqual(state.status, OrderStatus.UNKNOWN)
        self.assertTrue(any("exceeds expected order amount" in a for a in state.anomalies))

    def test_07_currency_mismatch(self):
        # Rule 10: Mismatched currencies must result in UNKNOWN with an anomaly.
        events = [
            Event(
                tenant_id="T1", order_id="O-206", event_id="ord-1", source="checkout",
                type=EventType.ORDER_CREATED, occurred_at="2026-11-01T10:00:00Z", ingested_at="2026-11-01T10:00:01Z",
                amount_cents=5000, currency="USD"
            ),
            Event(
                tenant_id="T1", order_id="O-206", event_id="pay-1", source="payments",
                type=EventType.PAYMENT_CAPTURED, occurred_at="2026-11-01T10:05:00Z", ingested_at="2026-11-01T10:05:01Z",
                attempt_id="A-1", capture_id="CAP-1", amount_cents=5000, currency="EUR"
            ),
        ]
        state = reconcile_order("T1", "O-206", events)
        self.assertEqual(state.status, OrderStatus.UNKNOWN)
        self.assertTrue(any("Currency mismatch" in a for a in state.anomalies))

    def test_08_correction_1_malformed_financial_record_preserved_and_yields_unknown(self):
        # Correction 1: Never silently discard malformed financial records.
        # Preserve parsing errors and return UNKNOWN whenever relevant financial evidence becomes unreliable.
        pe = ParseError(
            line_number=42,
            raw_line='{"tenant_id": "T1", "order_id": "O-207", "type": "PAYMENT_CAPTURED", ...}',
            error="PAYMENT_CAPTURED requires a non-empty capture_id",
            tenant_id="T1",
            order_id="O-207",
        )
        events = [
            Event(
                tenant_id="T1", order_id="O-207", event_id="ord-1", source="checkout",
                type=EventType.ORDER_CREATED, occurred_at="2026-11-01T10:00:00Z", ingested_at="2026-11-01T10:00:01Z",
                amount_cents=5000, currency="USD"
            )
        ]
        state = reconcile_order("T1", "O-207", events, parse_errors=[pe])
        self.assertEqual(state.status, OrderStatus.UNKNOWN)
        self.assertIsNone(state.captured_cents)
        self.assertTrue(any("Parsing/validation error at line 42" in a for a in state.anomalies))

    def test_09_correction_2_strict_source_validation(self):
        # Correction 2: Enforce strict source validation for all six event types.
        # e.g., ORDER_CREATED from payments or PAYMENT_CAPTURED from checkout must be rejected
        raw_bad_source = '{"tenant_id": "T1", "order_id": "O-208", "event_id": "ev-1", "source": "checkout", "type": "PAYMENT_CAPTURED", "occurred_at": "2026-11-01T10:00:00Z", "ingested_at": "2026-11-01T10:00:01Z", "capture_id": "CAP-1", "amount_cents": 5000}'
        event, err = parse_event_line(1, raw_bad_source)
        self.assertIsNone(event)
        self.assertIsNotNone(err)
        self.assertIn("Invalid source 'checkout' for event type 'PAYMENT_CAPTURED'", err.error)

    def test_10_boolean_amount_rejected_in_order_created(self):
        # Strict integer check: booleans (True/False) must not be accepted as monetary amounts
        for bool_val in [True, False]:
            raw_line = f'{{"tenant_id": "T1", "order_id": "O-BOOL-1", "event_id": "ev-b1", "source": "checkout", "type": "ORDER_CREATED", "occurred_at": "2026-11-01T10:00:00Z", "ingested_at": "2026-11-01T10:00:01Z", "amount_cents": {str(bool_val).lower()}, "currency": "USD"}}'
            event, err = parse_event_line(1, raw_line)
            self.assertIsNone(event)
            self.assertIsNotNone(err)
            self.assertIn("ORDER_CREATED must have non-negative integer amount_cents", err.error)

    def test_11_boolean_amount_rejected_in_payment_captured(self):
        # Strict integer check: booleans (True/False) must not be accepted in PAYMENT_CAPTURED
        for bool_val in [True, False]:
            raw_line = f'{{"tenant_id": "T1", "order_id": "O-BOOL-2", "event_id": "ev-b2", "source": "payments", "type": "PAYMENT_CAPTURED", "occurred_at": "2026-11-01T10:00:00Z", "ingested_at": "2026-11-01T10:00:01Z", "capture_id": "CAP-1", "amount_cents": {str(bool_val).lower()}}}'
            event, err = parse_event_line(1, raw_line)
            self.assertIsNone(event)
            self.assertIsNotNone(err)
            self.assertIn("PAYMENT_CAPTURED must have positive integer amount_cents", err.error)

    def test_12_boolean_amount_rejected_in_refund_issued(self):
        # Strict integer check: booleans (True/False) must not be accepted in REFUND_ISSUED
        for bool_val in [True, False]:
            raw_line = f'{{"tenant_id": "T1", "order_id": "O-BOOL-3", "event_id": "ev-b3", "source": "payments", "type": "REFUND_ISSUED", "occurred_at": "2026-11-01T10:00:00Z", "ingested_at": "2026-11-01T10:00:01Z", "capture_id": "CAP-1", "refund_id": "REF-1", "amount_cents": {str(bool_val).lower()}}}'
            event, err = parse_event_line(1, raw_line)
            self.assertIsNone(event)
            self.assertIsNotNone(err)
            self.assertIn("REFUND_ISSUED must have positive integer amount_cents", err.error)


if __name__ == "__main__":
    unittest.main()

