"""Build the made-up Brightvale demo database used by the SQL route.

    python -m docthread.agents.sql_seed                      # writes ./data/sample/brightvale.db
    python -m docthread.agents.sql_seed /tmp/brightvale.db   # any path

Everything is invented. A fixed random seed makes the numbers the same on every machine.
"""

from __future__ import annotations

import random
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

REGIONS = ["North", "South", "East", "West", "Central"]
SEVERITIES = ["SEV1", "SEV2", "SEV3"]
BILL_STATUS = ["paid", "overdue", "disputed"]
PLANS = ["standard", "green", "hardship", "business"]
CAUSES = ["storm", "equipment failure", "vegetation", "planned maintenance", "third-party damage"]
_FIRST = [
    "Ari",
    "Bela",
    "Cato",
    "Dara",
    "Eno",
    "Faye",
    "Gil",
    "Hana",
    "Ivo",
    "Juno",
    "Kai",
    "Lena",
    "Milo",
    "Nia",
]
_LAST = ["Ashford", "Brook", "Calder", "Dunmore", "Elwood", "Fenwick", "Garrow", "Holt", "Ingram", "Jessop"]

SCHEMA = """
DROP TABLE IF EXISTS bills;
DROP TABLE IF EXISTS outages;
DROP TABLE IF EXISTS customers;
CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT NOT NULL, region TEXT NOT NULL, plan TEXT NOT NULL,
                        joined_on TEXT NOT NULL);
CREATE TABLE outages (id INTEGER PRIMARY KEY, region TEXT NOT NULL, severity TEXT NOT NULL,
                      cause TEXT NOT NULL,
                      customers_affected INTEGER NOT NULL, started_at TEXT NOT NULL, ended_at TEXT NOT NULL);
CREATE TABLE bills (id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL REFERENCES customers(id),
                    amount REAL NOT NULL, status TEXT NOT NULL, issued_on TEXT NOT NULL,
                    due_on TEXT NOT NULL);
"""

COUNTS = {"customers": 200, "outages": 60, "bills": 500}


def _customers(rng: random.Random, start: datetime) -> list[tuple]:
    rows = []
    for i in range(1, COUNTS["customers"] + 1):
        name = f"{rng.choice(_FIRST)} {rng.choice(_LAST)}"
        joined = start - timedelta(days=rng.randint(30, 2000))
        rows.append((i, name, rng.choice(REGIONS), rng.choice(PLANS), joined.date().isoformat()))
    return rows


def _outages(rng: random.Random, start: datetime) -> list[tuple]:
    rows = []
    for i in range(1, COUNTS["outages"] + 1):
        sev = rng.choices(SEVERITIES, weights=[1, 3, 6])[0]
        affected = {
            "SEV1": rng.randint(10_001, 40_000),
            "SEV2": rng.randint(1_000, 10_000),
            "SEV3": rng.randint(20, 999),
        }[sev]
        began = start - timedelta(days=rng.randint(0, 365), minutes=rng.randint(0, 1440))
        ended = began + timedelta(minutes=rng.randint(20, 60 * 36))
        rows.append(
            (
                i,
                rng.choice(REGIONS),
                sev,
                rng.choice(CAUSES),
                affected,
                began.isoformat(timespec="minutes"),
                ended.isoformat(timespec="minutes"),
            )
        )
    return rows


def _bills(rng: random.Random, start: datetime) -> list[tuple]:
    rows = []
    for i in range(1, COUNTS["bills"] + 1):
        issued = start - timedelta(days=rng.randint(0, 365))
        status = rng.choices(BILL_STATUS, weights=[80, 15, 5])[0]
        rows.append(
            (
                i,
                rng.randint(1, COUNTS["customers"]),
                round(rng.uniform(25, 420), 2),
                status,
                issued.date().isoformat(),
                (issued + timedelta(days=21)).date().isoformat(),
            )
        )
    return rows


def seed(path: str | Path, seed_value: int = 42) -> Path:
    """(Re)create the demo tables at `path`. Returns the path."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed_value)
    start = datetime(2026, 6, 30, 12, 0)
    with sqlite3.connect(path) as conn:
        conn.executescript(SCHEMA)
        conn.executemany("INSERT INTO customers VALUES (?,?,?,?,?)", _customers(rng, start))
        conn.executemany("INSERT INTO outages VALUES (?,?,?,?,?,?,?)", _outages(rng, start))
        conn.executemany("INSERT INTO bills VALUES (?,?,?,?,?,?)", _bills(rng, start))
    return path


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    path = seed(args[0] if args else "./data/sample/brightvale.db")
    print(f"seeded {path} with {COUNTS}")  # noqa: T201
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
