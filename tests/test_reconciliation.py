import unittest
from traceguard.engine import reconcile_order
from traceguard.models import Event, EventType, OrderStatus


class TestReconciliationPrecedence(unittest.TestCase):
    def test_01_paid_exact_match(self):
        events = [
            Event(
                tenant_id="T1", order_id="O-100", event_id="ord-1", source="checkout",
                type=EventType.ORDER_CREATED, occurred_at="2026-11-01T10:00:00Z", ingested_at="2026-11-01T10:00:01Z",
                amount_cents=5000, currency="USD"
            ),
            Event(
                tenant_id="T1", order_id="O-100", event_id="pay-1", source="payments",
                type=EventType.PAYMENT_CAPTURED, occurred_at="2026-11-01T10:05:00Z", ingested_at="2026-11-01T10:05:01Z",
                attempt_id="A-1", capture_id="CAP-1", amount_cents=5000, currency="USD"
            )
        ]
        state = reconcile_order("T1", "O-100", events)
        self.assertEqual(state.status, OrderStatus.PAID)
        self.assertEqual(state.captured_cents, 5000)
        self.assertEqual(state.refunded_cents, 0)
        self.assertEqual(state.net_paid_cents, 5000)
        self.assertIn("ord-1", state.evidence_event_ids)
        self.assertIn("pay-1", state.evidence_event_ids)

    def test_02_paid_multiple_captures(self):
        events = [
            Event(
                tenant_id="T1", order_id="O-101", event_id="ord-1", source="checkout",
                type=EventType.ORDER_CREATED, occurred_at="2026-11-01T10:00:00Z", ingested_at="2026-11-01T10:00:01Z",
                amount_cents=10000, currency="USD"
            ),
            Event(
                tenant_id="T1", order_id="O-101", event_id="pay-1", source="payments",
                type=EventType.PAYMENT_CAPTURED, occurred_at="2026-11-01T10:05:00Z", ingested_at="2026-11-01T10:05:01Z",
                attempt_id="A-1", capture_id="CAP-1", amount_cents=6000, currency="USD"
            ),
            Event(
                tenant_id="T1", order_id="O-101", event_id="pay-2", source="payments",
                type=EventType.PAYMENT_CAPTURED, occurred_at="2026-11-01T10:10:00Z", ingested_at="2026-11-01T10:10:01Z",
                attempt_id="A-2", capture_id="CAP-2", amount_cents=4000, currency="USD"
            )
        ]
        state = reconcile_order("T1", "O-101", events)
        self.assertEqual(state.status, OrderStatus.PAID)
        self.assertEqual(state.captured_cents, 10000)
        self.assertEqual(state.net_paid_cents, 10000)

    def test_03_partially_paid(self):
        events = [
            Event(
                tenant_id="T1", order_id="O-102", event_id="ord-1", source="checkout",
                type=EventType.ORDER_CREATED, occurred_at="2026-11-01T10:00:00Z", ingested_at="2026-11-01T10:00:01Z",
                amount_cents=10000, currency="USD"
            ),
            Event(
                tenant_id="T1", order_id="O-102", event_id="pay-1", source="payments",
                type=EventType.PAYMENT_CAPTURED, occurred_at="2026-11-01T10:05:00Z", ingested_at="2026-11-01T10:05:01Z",
                attempt_id="A-1", capture_id="CAP-1", amount_cents=4000, currency="USD"
            )
        ]
        state = reconcile_order("T1", "O-102", events)
        self.assertEqual(state.status, OrderStatus.PARTIALLY_PAID)
        self.assertEqual(state.captured_cents, 4000)
        self.assertEqual(state.net_paid_cents, 4000)

    def test_04_unpaid_with_failure_evidence(self):
        events = [
            Event(
                tenant_id="T1", order_id="O-103", event_id="ord-1", source="checkout",
                type=EventType.ORDER_CREATED, occurred_at="2026-11-01T10:00:00Z", ingested_at="2026-11-01T10:00:01Z",
                amount_cents=10000, currency="USD"
            ),
            Event(
                tenant_id="T1", order_id="O-103", event_id="fail-1", source="payments",
                type=EventType.PAYMENT_FAILED, occurred_at="2026-11-01T10:05:00Z", ingested_at="2026-11-01T10:05:01Z",
                attempt_id="A-1"
            )
        ]
        state = reconcile_order("T1", "O-103", events)
        self.assertEqual(state.status, OrderStatus.UNPAID)
        self.assertEqual(state.captured_cents, 0)
        self.assertEqual(state.net_paid_cents, 0)

    def test_05_failed_attempt_does_not_cancel_successful_capture(self):
        # Rule 03: A failed payment attempt does not cancel a successful capture on a different attempt
        events = [
            Event(
                tenant_id="T1", order_id="O-104", event_id="ord-1", source="checkout",
                type=EventType.ORDER_CREATED, occurred_at="2026-11-01T10:00:00Z", ingested_at="2026-11-01T10:00:01Z",
                amount_cents=12900, currency="USD"
            ),
            Event(
                tenant_id="T1", order_id="O-104", event_id="fail-1", source="payments",
                type=EventType.PAYMENT_FAILED, occurred_at="2026-11-01T10:05:00Z", ingested_at="2026-11-01T10:05:01Z",
                attempt_id="A-1"
            ),
            Event(
                tenant_id="T1", order_id="O-104", event_id="pay-1", source="payments",
                type=EventType.PAYMENT_CAPTURED, occurred_at="2026-11-01T10:08:00Z", ingested_at="2026-11-01T10:08:01Z",
                attempt_id="A-2", capture_id="CAP-1", amount_cents=12900, currency="USD"
            )
        ]
        state = reconcile_order("T1", "O-104", events)
        self.assertEqual(state.status, OrderStatus.PAID)
        self.assertEqual(state.captured_cents, 12900)
        self.assertEqual(state.net_paid_cents, 12900)

    def test_06_fully_refunded(self):
        events = [
            Event(
                tenant_id="T1", order_id="O-105", event_id="ord-1", source="checkout",
                type=EventType.ORDER_CREATED, occurred_at="2026-11-01T10:00:00Z", ingested_at="2026-11-01T10:00:01Z",
                amount_cents=5000, currency="USD"
            ),
            Event(
                tenant_id="T1", order_id="O-105", event_id="pay-1", source="payments",
                type=EventType.PAYMENT_CAPTURED, occurred_at="2026-11-01T10:05:00Z", ingested_at="2026-11-01T10:05:01Z",
                attempt_id="A-1", capture_id="CAP-1", amount_cents=5000, currency="USD"
            ),
            Event(
                tenant_id="T1", order_id="O-105", event_id="ref-1", source="payments",
                type=EventType.REFUND_ISSUED, occurred_at="2026-11-01T11:00:00Z", ingested_at="2026-11-01T11:00:01Z",
                capture_id="CAP-1", refund_id="REF-1", amount_cents=5000, currency="USD"
            )
        ]
        state = reconcile_order("T1", "O-105", events)
        self.assertEqual(state.status, OrderStatus.REFUNDED)
        self.assertEqual(state.captured_cents, 5000)
        self.assertEqual(state.refunded_cents, 5000)
        self.assertEqual(state.net_paid_cents, 0)

    def test_07_partially_refunded(self):
        events = [
            Event(
                tenant_id="T1", order_id="O-106", event_id="ord-1", source="checkout",
                type=EventType.ORDER_CREATED, occurred_at="2026-11-01T10:00:00Z", ingested_at="2026-11-01T10:00:01Z",
                amount_cents=5000, currency="USD"
            ),
            Event(
                tenant_id="T1", order_id="O-106", event_id="pay-1", source="payments",
                type=EventType.PAYMENT_CAPTURED, occurred_at="2026-11-01T10:05:00Z", ingested_at="2026-11-01T10:05:01Z",
                attempt_id="A-1", capture_id="CAP-1", amount_cents=5000, currency="USD"
            ),
            Event(
                tenant_id="T1", order_id="O-106", event_id="ref-1", source="payments",
                type=EventType.REFUND_ISSUED, occurred_at="2026-11-01T11:00:00Z", ingested_at="2026-11-01T11:00:01Z",
                capture_id="CAP-1", refund_id="REF-1", amount_cents=2000, currency="USD"
            )
        ]
        state = reconcile_order("T1", "O-106", events)
        self.assertEqual(state.status, OrderStatus.PARTIALLY_REFUNDED)
        self.assertEqual(state.captured_cents, 5000)
        self.assertEqual(state.refunded_cents, 2000)
        self.assertEqual(state.net_paid_cents, 3000)

    def test_08_disputed_open_chargeback_takes_precedence_over_paid(self):
        events = [
            Event(
                tenant_id="T1", order_id="O-107", event_id="ord-1", source="checkout",
                type=EventType.ORDER_CREATED, occurred_at="2026-11-01T10:00:00Z", ingested_at="2026-11-01T10:00:01Z",
                amount_cents=5000, currency="USD"
            ),
            Event(
                tenant_id="T1", order_id="O-107", event_id="pay-1", source="payments",
                type=EventType.PAYMENT_CAPTURED, occurred_at="2026-11-01T10:05:00Z", ingested_at="2026-11-01T10:05:01Z",
                attempt_id="A-1", capture_id="CAP-1", amount_cents=5000, currency="USD"
            ),
            Event(
                tenant_id="T1", order_id="O-107", event_id="cb-1", source="payments",
                type=EventType.CHARGEBACK_OPENED, occurred_at="2026-11-01T12:00:00Z", ingested_at="2026-11-01T12:00:01Z",
                capture_id="CAP-1"
            )
        ]
        state = reconcile_order("T1", "O-107", events)
        self.assertEqual(state.status, OrderStatus.DISPUTED)
        # Note: totals remain preserved
        self.assertEqual(state.captured_cents, 5000)
        self.assertEqual(state.refunded_cents, 0)
        self.assertEqual(state.net_paid_cents, 5000)


if __name__ == "__main__":
    unittest.main()

