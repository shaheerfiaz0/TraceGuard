import unittest
from traceguard.investigator import InvestigationWorkflow
from traceguard.models import Event, EventType, OrderStatus
from traceguard.tools import EventStore, ToolExecutionError


class TestToolsRetryAndFaultTolerance(unittest.TestCase):
    def setUp(self):
        self.events = [
            Event(
                tenant_id="T1", order_id="O-400", event_id="ord-1", source="checkout",
                type=EventType.ORDER_CREATED, occurred_at="2026-11-01T10:00:00Z", ingested_at="2026-11-01T10:00:01Z",
                amount_cents=5000, currency="USD"
            ),
            Event(
                tenant_id="T1", order_id="O-400", event_id="pay-1", source="payments",
                type=EventType.PAYMENT_CAPTURED, occurred_at="2026-11-01T10:05:00Z", ingested_at="2026-11-01T10:05:01Z",
                attempt_id="A-1", capture_id="CAP-1", amount_cents=5000, currency="USD"
            )
        ]

    def test_01_tool_transient_failure_succeeds_on_retry(self):
        # Correction 4 & PDF Section 5: Show at least one failed tool call followed by a bounded retry
        store = EventStore(self.events)
        # Simulate 1 transient failure on get_payment_events, then succeeds on retry 1
        store.simulate_failure("get_payment_events", failures_before_success=1)

        events, attempts = store.get_payment_events("T1", "O-400", max_retries=2)
        self.assertEqual(len(events), 1)
        self.assertEqual(attempts, 2)  # Succeeded on 2nd attempt

    def test_02_tool_exhausts_retries_and_raises(self):
        # Correction 4: Bounded retries must not retry indefinitely; raises on exhaustion
        store = EventStore(self.events)
        store.simulate_permanent_failure("get_order")

        with self.assertRaises(ToolExecutionError) as ctx:
            store.get_order("T1", "O-400", max_retries=2)

        self.assertIn("failed after 3 attempts", str(ctx.exception))

    def test_03_investigation_workflow_graceful_fallback_on_tool_failure(self):
        # Correction 4: Investigation workflow gracefully catches tool failure and returns UNKNOWN with fallback anomaly
        store = EventStore(self.events)
        store.simulate_permanent_failure("get_payment_events")

        workflow = InvestigationWorkflow(store)
        result = workflow.investigate(tenant_id="T1", order_id="O-400", question="Was order paid?")

        # Since payment events could not be fetched due to failure, status falls back without crash
        self.assertTrue(any("Tool failure fallback" in a for a in result.anomalies))


if __name__ == "__main__":
    unittest.main()

