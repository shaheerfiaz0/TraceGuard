"""CLI entry point for TraceGuard.

PDF Section 6:
python run.py --events data/events.jsonl --tenant T1 --order O-201 --question "Was this order paid?"
"""

import argparse
import json
import sys
from traceguard.investigator import InvestigationWorkflow
from traceguard.parser import parse_events_file
from traceguard.tools import EventStore


def main():
    parser = argparse.ArgumentParser(description="TraceGuard: Incident Investigation System")
    parser.add_argument("--events", required=True, help="Path to events.jsonl file")
    parser.add_argument("--tenant", required=True, help="Tenant ID")
    parser.add_argument("--order", required=True, help="Order ID")
    parser.add_argument("--question", default="", help="Investigation question")

    args = parser.parse_args()

    try:
        events, parse_errors = parse_events_file(args.events)
    except Exception as e:
        sys.stderr.write(f"Failed to read events file: {e}\n")
        sys.exit(1)

    store = EventStore(events, parse_errors)
    investigator = InvestigationWorkflow(store)
    result = investigator.investigate(
        tenant_id=args.tenant,
        order_id=args.order,
        question=args.question,
    )

    print(json.dumps(result.to_dict(), indent=2))


if __name__ == "__main__":
    main()

