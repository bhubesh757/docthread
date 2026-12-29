"""Ask several questions concurrently with AsyncClient.

python sdk/python/examples/async_example.py
"""

import asyncio

from docthread_sdk import AsyncClient

QUESTIONS = [
    "What is the late fee cap?",
    "What does meter error E-317 mean?",
    "How long can a customer stay on the Hardship Plan?",
]


async def main() -> None:
    async with AsyncClient() as client:
        answers = await asyncio.gather(*(client.chat.ask(q) for q in QUESTIONS))
        for question, answer in zip(QUESTIONS, answers, strict=True):
            print(f"Q: {question}\nA: {answer.answer}\n")
        async for event in client.chat.stream("Summarise the outage severity levels"):
            if event.event == "token":
                print(event.text, end="", flush=True)  # type: ignore[attr-defined]
        print()


if __name__ == "__main__":
    asyncio.run(main())
