"""Stream an answer token by token, then print the sources.

python sdk/python/examples/streaming.py "What happens in a SEV1 outage?"
"""

import sys

from docthread_sdk import Client
from docthread_sdk.models import DoneEvent, ErrorEvent, RouteEvent, SourcesEvent, TokenEvent


def main(question: str) -> None:
    with Client() as client:
        for event in client.chat.stream(question):
            if isinstance(event, RouteEvent):
                print(f"(route: {event.route})")
            elif isinstance(event, TokenEvent):
                print(event.text, end="", flush=True)
            elif isinstance(event, SourcesEvent):
                print("\n\nSources:")
                for cite in event.citations:
                    print(f"  - {cite.label}")
            elif isinstance(event, DoneEvent):
                print(f"\nconfidence={event.answer.confidence:.2f} request_id={event.answer.request_id}")
            elif isinstance(event, ErrorEvent):
                print(f"\nerror: {event.code} {event.message}", file=sys.stderr)


if __name__ == "__main__":
    main(" ".join(sys.argv[1:]) or "What happens in a SEV1 outage?")
