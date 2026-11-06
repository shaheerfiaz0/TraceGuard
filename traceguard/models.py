"""Data models and enums for TraceGuard incident investigation system."""

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class EventType(str, Enum):
    ORDER_CREATED = "ORDER_CREATED"
    PAYMENT_FAILED = "PAYMENT_FAILED"
    PAYMENT_CAPTURED = "PAYMENT_CAPTURED"
    REFUND_ISSUED = "REFUND_ISSUED"
    CHARGEBACK_OPENED = "CHARGEBACK_OPENED"
    NOTE = "NOTE"


class OrderStatus(str, Enum):
    PAID = "PAID"
    UNPAID = "UNPAID"
    PARTIALLY_PAID = "PARTIALLY_PAID"
    PARTIALLY_REFUNDED = "PARTIALLY_REFUNDED"
    REFUNDED = "REFUNDED"
    DISPUTED = "DISPUTED"
    UNKNOWN = "UNKNOWN"


class ConfidenceLevel(str, Enum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


# Strict authoritative sources allowed for each event type
ALLOWED_EVENT_SOURCES = {
    EventType.ORDER_CREATED: {"checkout"},
    EventType.PAYMENT_FAILED: {"payments"},
    EventType.PAYMENT_CAPTURED: {"payments"},
    EventType.REFUND_ISSUED: {"payments"},
    EventType.CHARGEBACK_OPENED: {"payments"},
    EventType.NOTE: {"support"},
}


@dataclass(frozen=True)
class Event:
    """Represents a validated event parsed from raw JSON lines."""
    tenant_id: str
    order_id: str
    event_id: str
    source: str
    type: EventType
    occurred_at: str
    ingested_at: str
    attempt_id: Optional[str] = None
    capture_id: Optional[str] = None
    refund_id: Optional[str] = None
    amount_cents: Optional[int] = None
    currency: Optional[str] = None
    text: Optional[str] = None
    raw_payload: Dict[str, Any] = field(default_factory=dict, hash=False, compare=False)

    def substantive_fields(self) -> Dict[str, Any]:
        """Substantive fields for deduplication.

        A change in ingested_at alone does not make an event new.
        """
        return {
            "tenant_id": self.tenant_id,
            "order_id": self.order_id,
            "source": self.source,
            "type": self.type.value,
            "occurred_at": self.occurred_at,
            "attempt_id": self.attempt_id,
            "capture_id": self.capture_id,
            "refund_id": self.refund_id,
            "amount_cents": self.amount_cents,
            "currency": self.currency,
            "text": self.text,
        }


@dataclass
class ParseError:
    """Represents a malformed line or validation error during parsing."""
    line_number: int
    raw_line: str
    error: str
    tenant_id: Optional[str] = None
    order_id: Optional[str] = None
    event_id: Optional[str] = None


@dataclass
class FinancialState:
    """Deterministic financial reconciliation result."""
    status: OrderStatus
    captured_cents: Optional[int]
    refunded_cents: Optional[int]
    net_paid_cents: Optional[int]
    expected_order_cents: Optional[int]
    currency: Optional[str]
    anomalies: List[str]
    evidence_event_ids: List[str]
    has_integrity_failure: bool = False


@dataclass
class InvestigationResult:
    """Final output object conforming to assessment requirements."""
    status: OrderStatus
    captured_cents: Optional[int]
    refunded_cents: Optional[int]
    net_paid_cents: Optional[int]
    anomalies: List[str]
    evidence_event_ids: List[str]
    explanation: str
    confidence: ConfidenceLevel

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status.value,
            "captured_cents": self.captured_cents,
            "refunded_cents": self.refunded_cents,
            "net_paid_cents": self.net_paid_cents,
            "anomalies": self.anomalies,
            "evidence_event_ids": self.evidence_event_ids,
            "explanation": self.explanation,
            "confidence": self.confidence.value,
        }

