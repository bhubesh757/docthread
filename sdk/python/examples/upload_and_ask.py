"""Upload a document into a group, wait for ingestion, then ask about it in a session.

python sdk/python/examples/upload_and_ask.py data/sample/docs/field-crew-safety.md
"""

import sys

from docthread_sdk import Client, DocThreadAPIError


def main(path: str) -> None:
    with Client() as client:
        result = client.documents.upload(path, groups=["field-crew"], metadata={"owner": "safety-team"})
        print(f"Ingested {result.source}: {result.chunks} chunks, skipped={result.skipped}")

        session = client.sessions.create(title="Safety questions")
        try:
            answer = client.chat.ask("When must overhead line work stop?", session_id=session.id)
        except DocThreadAPIError as exc:  # e.g. PermissionDeniedError if your key is not in field-crew
            print(f"Request failed: {exc}")
            return
        print(answer.answer)
        follow_up = client.chat.ask("And for lone workers?", session_id=session.id)
        print(follow_up.answer)
        client.feedback.send(follow_up.request_id, "up", comment="clear answer")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "data/sample/docs/field-crew-safety.md")
