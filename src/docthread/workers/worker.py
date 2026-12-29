"""Worker process.

python -m docthread.workers.worker            # RQ worker when DOCTHREAD_QUEUE_BACKEND=rq, else a polling worker
python -m docthread.workers.worker --poll     # always poll the jobs table
python -m docthread.workers.worker --once     # run what is queued, then exit (handy in cron or tests)
"""

from __future__ import annotations

import argparse
import logging
import signal
import time
from typing import Any

log = logging.getLogger("docthread.workers")


def poll_forever(c: Any, interval_s: float = 2.0, *, max_loops: int | None = None) -> int:
    """Run queued jobs until stopped (SIGTERM/SIGINT). Returns the number of jobs run."""
    stop = {"flag": False}

    def _stop(*_: Any) -> None:
        stop["flag"] = True

    try:
        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
    except ValueError:  # not in the main thread (tests)
        pass
    total, loops = 0, 0
    while not stop["flag"]:
        n = c.jobs.run_pending()
        total += n
        loops += 1
        if max_loops is not None and loops >= max_loops:
            break
        if n == 0:
            time.sleep(interval_s)
    return total


def run_rq_worker(c: Any) -> None:
    from redis import Redis
    from rq import Queue, Worker

    conn = Redis.from_url(c.settings.redis_url)
    queue = Queue(getattr(c.settings, "queue_name", "docthread-ingest"), connection=conn)
    Worker([queue], connection=conn).work(with_scheduler=False)


def main(argv: list[str] | None = None) -> int:
    from docthread.container import get_container

    ap = argparse.ArgumentParser(description="DocThread ingestion worker")
    ap.add_argument("--poll", action="store_true", help="poll the jobs table instead of using RQ")
    ap.add_argument("--once", action="store_true", help="run queued jobs once and exit")
    ap.add_argument("--interval", type=float, default=2.0)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    c = get_container()
    if args.once:
        n = c.jobs.run_pending(limit=1000)
        log.info("ran %s job(s)", n)
        return 0
    if c.settings.queue_backend == "rq" and not args.poll:
        log.info("starting RQ worker on %s", c.settings.redis_url)
        run_rq_worker(c)
        return 0
    log.info("starting polling worker every %.1fs", args.interval)
    poll_forever(c, args.interval)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
