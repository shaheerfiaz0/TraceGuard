"""Tool interfaces with tenant isolation, bounded retries, and simulated failure handling.

PDF Section 4: Expose the following three tool interfaces:
- get_order(tenant_id, order_id)
- get_payment_events(tenant_id, order_id)
- get_support_notes(tenant_id, order_id)

PDF Section 5 & Correction 4:
Demonstrate behavior for tool failures, bounded retry, and clear fallback.
Do not implement unlimited retries.
"""

import time
from typing import Callable, Dict, List, Tuple, TypeVar
from traceguard.models import Event, EventType, ParseError

T = TypeVar("T")


class ToolExecutionError(Exception):
    """Exception raised when a tool fails unrecoverably or exhausts retries."""
    pass


class EventStore:
    """In-memory index over parsed events and preserved errors, scoped by tenant."""

    def __init__(self, events: List[Event], parse_errors: Optional[List[ParseError]] = None):
        self.events = list(events)
        self.parse_errors = list(parse_errors or [])

        # Simulation configuration for tests & resilience demonstration
        self.fail_mode: Dict[str, Dict[str, int]] = {}  # tool_name -> {"failures_remaining": count}
        self.timeout_mode: Dict[str, bool] = {}

    def simulate_failure(self, tool_name: str, failures_before_success: int = 1):
        """Simulate a transient failure that recovers after N attempts."""
        self.fail_mode[tool_name] = {"failures_remaining": failures_before_success}

    def simulate_permanent_failure(self, tool_name: str):
        """Simulate an unrecoverable failure that exhausts retries."""
        self.fail_mode[tool_name] = {"failures_remaining": 99999}

    def _execute_with_bounded_retry(
        self,
        tool_name: str,
        func: Callable[[], T],
        max_retries: int = 2,
        backoff_seconds: float = 0.01,
    ) -> Tuple[T, int]:
        """Execute tool call with bounded retry. Returns (result, attempts_taken)."""
        attempts = 0
        last_error = None

        while attempts <= max_retries:
            attempts += 1
            # Check simulation failure hook
            if tool_name in self.fail_mode and self.fail_mode[tool_name]["failures_remaining"] > 0:
                self.fail_mode[tool_name]["failures_remaining"] -= 1
                last_error = ToolExecutionError(f"Simulated transient network/storage failure in {tool_name}")
                if attempts <= max_retries:
                    time.sleep(backoff_seconds)
                    continue
                else:
                    break

            try:
                result = func()
                return result, attempts
            except Exception as e:
                last_error = e
                if attempts <= max_retries:
                    time.sleep(backoff_seconds)
                else:
                    break

        raise ToolExecutionError(
            f"Tool '{tool_name}' failed after {attempts} attempts. Error: {str(last_error)}"
        )

    def get_order(
        self,
        tenant_id: str,
        order_id: str,
        max_retries: int = 2,
    ) -> Tuple[List[Event], int]:
        """Get ALL ORDER_CREATED events for a tenant and order with bounded retry.

        Returns a list so that conflicting ORDER_CREATED records are visible to the
        engine rather than being silently hidden by returning only the first record.
        The engine is the sole arbiter of integrity: it will detect conflicts and
        produce an UNKNOWN status with an integrity anomaly.
        """
        def _fetch() -> List[Event]:
            return [
                e for e in self.events
                if e.tenant_id == tenant_id and e.order_id == order_id and e.type == EventType.ORDER_CREATED
            ]

        return self._execute_with_bounded_retry("get_order", _fetch, max_retries=max_retries)

    def get_payment_events(
        self,
        tenant_id: str,
        order_id: str,
        max_retries: int = 2,
    ) -> Tuple[List[Event], int]:
        """Get all payment-source events for a tenant and order with bounded retry.

        Returns ALL matching records without deduplication. Identical duplicates
        (same event_id, same substantive fields, possibly different ingested_at) are
        handled correctly by the engine. Conflicting records (same event_id, different
        substantive fields) must reach the engine so it can detect the integrity
        violation — silently discarding one here would mask the conflict.
        """
        def _fetch() -> List[Event]:
            payment_types = {
                EventType.PAYMENT_FAILED,
                EventType.PAYMENT_CAPTURED,
                EventType.REFUND_ISSUED,
                EventType.CHARGEBACK_OPENED,
            }
            return [
                e for e in self.events
                if e.tenant_id == tenant_id and e.order_id == order_id and e.type in payment_types
            ]

        return self._execute_with_bounded_retry("get_payment_events", _fetch, max_retries=max_retries)

    def get_support_notes(
        self,
        tenant_id: str,
        order_id: str,
        max_retries: int = 2,
    ) -> Tuple[List[Event], int]:
        """Get all support notes for a tenant and order with bounded retry."""
        def _fetch() -> List[Event]:
            return [
                e for e in self.events
                if e.tenant_id == tenant_id and e.order_id == order_id and e.type == EventType.NOTE
            ]

        return self._execute_with_bounded_retry("get_support_notes", _fetch, max_retries=max_retries)
