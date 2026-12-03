"""Run database recovery even when no broker or Celery worker is available.

    uv run python -m techresearch.support.monitor --once

The long-running mode uses the same bounded scanner every 15 seconds. It never
publishes a broker message or acquires a worker lease.
"""

import argparse
import asyncio
import json
from math import isfinite

from ..config import settings
from ..storage import make_sessions
from .runtime import SupportRunRuntime
from .scanning import RecoveryScanUnavailable, SupportRecoveryScanner


def _validate_interval(interval):
    if type(interval) not in {int, float} or not isfinite(interval) or interval <= 0:
        raise ValueError("扫描间隔必须为有限正数")


def _outcome(scanner):
    try:
        return {"status": "completed", **scanner.scan()}
    except RecoveryScanUnavailable:
        return {"status": "failed", "code": "recovery_scan_unavailable"}


def _print(result):
    print(json.dumps(result, ensure_ascii=False), flush=True)


async def serve(scanner, *, interval=15, stop_event=None, on_result=None):
    _validate_interval(interval)
    stop_event = stop_event if stop_event is not None else asyncio.Event()
    on_result = on_result if on_result is not None else _print
    loop = asyncio.get_running_loop()
    while not stop_event.is_set():
        started = loop.time()
        work = asyncio.create_task(asyncio.to_thread(_outcome, scanner))
        try:
            result = await asyncio.shield(work)
        except asyncio.CancelledError:
            # A cancelled asyncio wrapper cannot cancel an already running PG
            # transaction. Drain it before exiting, including a second cancel.
            while not work.done():
                try:
                    await asyncio.shield(work)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            if work.done() and not work.cancelled():
                work.exception()
            raise
        on_result(result)
        if stop_event.is_set():
            break
        try:
            await asyncio.wait_for(
                stop_event.wait(), timeout=max(0, interval - (loop.time() - started))
            )
        except TimeoutError:
            pass


def once(scanner):
    result = _outcome(scanner)
    _print(result)
    return 0 if result["status"] == "completed" else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description="独立PostgreSQL恢复扫描器，不依赖broker或worker")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=float, default=15)
    args = parser.parse_args(argv)
    try:
        _validate_interval(args.interval)
    except ValueError as exc:
        parser.error(str(exc))
    scanner = SupportRecoveryScanner(SupportRunRuntime(make_sessions(settings())))
    if args.once:
        return once(scanner)
    try:
        asyncio.run(serve(scanner, interval=args.interval))
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
