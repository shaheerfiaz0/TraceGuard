"""Parsing and low-level validation for TraceGuard event streams.

Correction 1 applied: Never silently discard malformed financial records.
Preserve parsing errors and associate them with tenant_id / order_id when available.
Correction 2 applied: Enforce strict source validation for all six event types.
"""

import json
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from traceguard.models import (
    ALLOWED_EVENT_SOURCES,
    Event,
    EventType,
    ParseError,
)


def _is_valid_iso8601(dt_str: Any) -> bool:
    if not isinstance(dt_str, str) or not dt_str.strip():
        return False
    try:
        # Accepts '2026-11-06T12:00:00Z', '+00:00', etc.
        datetime.fromisoformat(dt_str.replace("Z", "+00:00"))
        return True
    except Exception:
        return False


def parse_event_line(line_number: int, raw_line: str) -> Tuple[Optional[Event], Optional[ParseError]]:
    stripped = raw_line.strip()
    if not stripped:
        return None, None

    try:
        data = json.loads(stripped)
    except Exception as e:
        return None, ParseError(
            line_number=line_number,
            raw_line=raw_line,
            error=f"Invalid JSON syntax: {str(e)}",
        )

    if not isinstance(data, dict):
        return None, ParseError(
            line_number=line_number,
            raw_line=raw_line,
            error="Line is not a JSON object",
        )

    tenant_id = data.get("tenant_id")
    order_id = data.get("order_id")
    event_id = data.get("event_id")
    source = data.get("source")
    raw_type = data.get("type")
    occurred_at = data.get("occurred_at")
    ingested_at = data.get("ingested_at")

    # Required base fields check
    missing_fields = []
    for field_name, val in [
        ("tenant_id", tenant_id),
        ("order_id", order_id),
        ("event_id", event_id),
        ("source", source),
        ("type", raw_type),
        ("occurred_at", occurred_at),
        ("ingested_at", ingested_at),
    ]:
        if val is None or not str(val).strip():
            missing_fields.append(field_name)

    if missing_fields:
        return None, ParseError(
            line_number=line_number,
            raw_line=raw_line,
            tenant_id=str(tenant_id) if tenant_id else None,
            order_id=str(order_id) if order_id else None,
            event_id=str(event_id) if event_id else None,
            error=f"Missing essential fields: {', '.join(missing_fields)}",
        )

    # Validate Event Type
    try:
        event_type = EventType(str(raw_type))
    except ValueError:
        return None, ParseError(
            line_number=line_number,
            raw_line=raw_line,
            tenant_id=str(tenant_id),
            order_id=str(order_id),
            event_id=str(event_id),
            error=f"Unsupported event type: '{raw_type}'",
        )

    # Correction 2: Enforce strict source validation for all six event types
    allowed_sources = ALLOWED_EVENT_SOURCES.get(event_type, set())
    if str(source) not in allowed_sources:
        return None, ParseError(
            line_number=line_number,
            raw_line=raw_line,
            tenant_id=str(tenant_id),
            order_id=str(order_id),
            event_id=str(event_id),
            error=f"Invalid source '{source}' for event type '{event_type.value}'. Must be one of: {sorted(allowed_sources)}",
        )

    # Validate timestamps
    if not _is_valid_iso8601(occurred_at):
        return None, ParseError(
            line_number=line_number,
            raw_line=raw_line,
            tenant_id=str(tenant_id),
            order_id=str(order_id),
            event_id=str(event_id),
            error=f"Invalid occurred_at timestamp: '{occurred_at}'",
        )
    if not _is_valid_iso8601(ingested_at):
        return None, ParseError(
            line_number=line_number,
            raw_line=raw_line,
            tenant_id=str(tenant_id),
            order_id=str(order_id),
            event_id=str(event_id),
            error=f"Invalid ingested_at timestamp: '{ingested_at}'",
        )

    attempt_id = data.get("attempt_id")
    capture_id = data.get("capture_id")
    refund_id = data.get("refund_id")
    amount_cents = data.get("amount_cents")
    currency = data.get("currency")
    text = data.get("text")

    # Type-specific validation
    if event_type == EventType.ORDER_CREATED:
        if amount_cents is None or type(amount_cents) is not int or amount_cents < 0:
            return None, ParseError(
                line_number=line_number,
                raw_line=raw_line,
                tenant_id=str(tenant_id),
                order_id=str(order_id),
                event_id=str(event_id),
                error=f"ORDER_CREATED must have non-negative integer amount_cents, got: {amount_cents}",
            )
        if not currency or not isinstance(currency, str) or len(currency.strip()) != 3:
            return None, ParseError(
                line_number=line_number,
                raw_line=raw_line,
                tenant_id=str(tenant_id),
                order_id=str(order_id),
                event_id=str(event_id),
                error=f"ORDER_CREATED must have valid 3-letter currency code, got: {currency}",
            )

    elif event_type == EventType.PAYMENT_CAPTURED:
        if not capture_id or not str(capture_id).strip():
            return None, ParseError(
                line_number=line_number,
                raw_line=raw_line,
                tenant_id=str(tenant_id),
                order_id=str(order_id),
                event_id=str(event_id),
                error="PAYMENT_CAPTURED requires a non-empty capture_id",
            )
        if amount_cents is None or type(amount_cents) is not int or amount_cents <= 0:
            return None, ParseError(
                line_number=line_number,
                raw_line=raw_line,
                tenant_id=str(tenant_id),
                order_id=str(order_id),
                event_id=str(event_id),
                error=f"PAYMENT_CAPTURED must have positive integer amount_cents, got: {amount_cents}",
            )

    elif event_type == EventType.REFUND_ISSUED:
        if not capture_id or not str(capture_id).strip():
            return None, ParseError(
                line_number=line_number,
                raw_line=raw_line,
                tenant_id=str(tenant_id),
                order_id=str(order_id),
                event_id=str(event_id),
                error="REFUND_ISSUED requires a non-empty capture_id",
            )
        if not refund_id or not str(refund_id).strip():
            return None, ParseError(
                line_number=line_number,
                raw_line=raw_line,
                tenant_id=str(tenant_id),
                order_id=str(order_id),
                event_id=str(event_id),
                error="REFUND_ISSUED requires a non-empty refund_id",
            )
        if amount_cents is None or type(amount_cents) is not int or amount_cents <= 0:
            return None, ParseError(
                line_number=line_number,
                raw_line=raw_line,
                tenant_id=str(tenant_id),
                order_id=str(order_id),
                event_id=str(event_id),
                error=f"REFUND_ISSUED must have positive integer amount_cents, got: {amount_cents}",
            )

    elif event_type == EventType.CHARGEBACK_OPENED:
        if not capture_id or not str(capture_id).strip():
            return None, ParseError(
                line_number=line_number,
                raw_line=raw_line,
                tenant_id=str(tenant_id),
                order_id=str(order_id),
                event_id=str(event_id),
                error="CHARGEBACK_OPENED requires a non-empty capture_id reference",
            )

    event = Event(
        tenant_id=str(tenant_id),
        order_id=str(order_id),
        event_id=str(event_id),
        source=str(source),
        type=event_type,
        occurred_at=str(occurred_at),
        ingested_at=str(ingested_at),
        attempt_id=str(attempt_id) if attempt_id is not None else None,
        capture_id=str(capture_id) if capture_id is not None else None,
        refund_id=str(refund_id) if refund_id is not None else None,
        amount_cents=amount_cents if type(amount_cents) is int else None,
        currency=str(currency).upper() if currency else None,
        text=str(text) if text is not None else None,
        raw_payload=data,
    )
    return event, None


def parse_events_file(filepath: str) -> Tuple[List[Event], List[ParseError]]:
    """Parse JSONL file into valid events and preserved parse errors."""
    events: List[Event] = []
    errors: List[ParseError] = []

    with open(filepath, "r", encoding="utf-8") as f:
        for idx, line in enumerate(f, start=1):
            event, err = parse_event_line(idx, line)
            if err:
                errors.append(err)
            elif event:
                events.append(event)

    return events, errors

