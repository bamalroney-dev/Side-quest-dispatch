"""Run bounded research collection and export snapshot and source health."""
import argparse
import logging
from datetime import datetime, timezone
from pathlib import Path
from functools import partial
from time import monotonic

from .execution import collect_all, positive_seconds, run_source
from .storage import record_run, write_json

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path("research-data"))
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--source-seconds", type=positive_seconds, default=120)
    parser.add_argument("--total-seconds", type=positive_seconds, default=660)
    args = parser.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(levelname)s %(message)s")
    started = datetime.now(timezone.utc)
    start = monotonic()
    batches = collect_all(source_seconds=args.source_seconds, total_seconds=args.total_seconds,
                          run=partial(run_source, verbose=args.verbose))
    # Preserve the existing collection timestamp convention (after fetches).
    collected = datetime.now(timezone.utc).isoformat()
    usable = record_run(args.output_dir, collected, batches)
    report = {
        "schema_version": 1, "started_at": started.isoformat(),
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "duration_seconds": round(monotonic()-start, 3),
        "source_budget_seconds": args.source_seconds, "collection_budget_seconds": args.total_seconds,
        "usable": usable,
        "sources": [{"source": health["source"], "status": health["status"],
                     "attempted": health.get("attempted", True), "records": len(records),
                     "duration_seconds": health.get("duration_seconds"),
                     "execution_error": health.get("execution_error")} for records, health in batches],
    }
    write_json(args.output_dir / "execution-report.json", report)
    for records, health in batches:
        logging.info("%s collection %s (%s records, %ss, %s)", health["source"], health["status"],
                     len(records), health.get("duration_seconds"), health.get("execution_error", "normal"))
    logging.info("Reports in %s", args.output_dir)
    return int(not usable)

if __name__ == "__main__":
    raise SystemExit(main())
