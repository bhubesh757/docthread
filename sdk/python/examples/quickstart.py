"""Ask one question and print the cited answer.

Run (server in mock mode on :8000):
    export DOCTHREAD_BASE_URL=http://localhost:8000 DOCTHREAD_API_KEY=sk_live_...
    python sdk/python/examples/quickstart.py
"""

from docthread_sdk import Client


def main() -> None:
    with Client() as client:  # reads DOCTHREAD_BASE_URL and DOCTHREAD_API_KEY
        info = client.info()
        print(f"Connected to {info.name} {info.version} (mode={info.mode})")
        answer = client.chat.ask("When is a late fee charged and how much is it?")
        print(answer.answer)
        for i, cite in enumerate(answer.citations, start=1):
            print(f"  [{i}] {cite.label}  score={cite.score:.2f}")
        print(f"route={answer.route} confidence={answer.confidence:.2f} cached={answer.cached}")


if __name__ == "__main__":
    main()
