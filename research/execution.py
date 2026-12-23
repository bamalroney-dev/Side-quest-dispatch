"""Isolate each collector in a process with a hard wall-clock budget."""
import argparse
import json
import logging
import math
import subprocess
import sys
import tempfile
from pathlib import Path
from time import monotonic

from . import disney_food_blog, gaming
from .http import HttpClient
from .models import validate_article
from .storage import write_json

LOG = logging.getLogger(__name__)
COLLECTORS = {
    disney_food_blog.SOURCE: disney_food_blog.collect,
    gaming.POKEMON: gaming.collect_pokemon,
    gaming.EPIC: gaming.collect_epic,
    gaming.LUNA: gaming.collect_luna,
    gaming.OSRS: gaming.collect_osrs,
}

# Only these incident-affected sources receive a second isolated source attempt.
# HTTP transient retries and DFB fallback already operate inside their worker.
RECOVERY_SECONDS = {gaming.POKEMON: 45, gaming.EPIC: 60}
STATUS_RANK = {"failed": 0, "degraded": 1, "ok": 2}


def positive_seconds(value):
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError("Use a finite positive time budget")
    return seconds

def failed(source, code, elapsed, *, attempted=True, detail=None):
    result = {"source": source, "status": "failed", "method": None, "checks": [],
              "duration_seconds": round(elapsed, 3), "attempted": attempted,
              "execution_error": code}
    if detail:
        result["error_detail"] = detail
    return [], result

def validate_batch(source, records, health):
    if not isinstance(records, list) or not isinstance(health, dict):
        raise ValueError("Invalid collector result")
    if health.get("source") != source or health.get("status") not in {"ok", "degraded", "failed"}:
        raise ValueError("Invalid collector identity or status")
    if not isinstance(health.get("checks"), list) or any(
        not isinstance(check, dict) or type(check.get("attempts")) is not int or check["attempts"] < 0
        for check in health["checks"]):
        raise ValueError("Invalid endpoint diagnostics")
    if health["status"] == "failed" and records:
        raise ValueError("Failed collector returned records")
    for record in records:
        validate_article(record)
        if record["source"] != source:
            raise ValueError("Article belongs to a different source")

def run_source(source, seconds, *, runner=subprocess.run, clock=monotonic, verbose=False):
    start = clock()
    try:
        with tempfile.TemporaryDirectory(prefix="research-source-") as tmp:
            output = Path(tmp) / "batch.json"
            # No shell or shared database access in the collector process.
            command = [sys.executable, "-m", "research.execution", "--worker", source]
            if verbose:
                command.append("--verbose")
            result = runner(command + ["--output", str(output)], timeout=seconds, check=False)
            if result.returncode:
                return failed(source, "collector_exit", clock()-start,
                              detail=f"Worker exit status {result.returncode}")
            records, health = json.loads(output.read_text(encoding="utf-8"))
            validate_batch(source, records, health)
            health.update(duration_seconds=round(clock()-start, 3), attempted=True)
            return records, health
    except subprocess.TimeoutExpired:
        LOG.warning("%s exceeded its %.1fs collection budget", source, seconds)
        return failed(source, "source_timeout", clock()-start)
    except Exception as exc:
        LOG.warning("%s collector result rejected: %s", source, type(exc).__name__)
        return failed(source, "invalid_collector_result", clock()-start,
                      detail=type(exc).__name__)

def collect_all(*, source_seconds=120, total_seconds=660, sources=None,
                run=run_source, clock=monotonic):
    source_seconds, total_seconds = positive_seconds(source_seconds), positive_seconds(total_seconds)
    start = clock()
    batches = []
    for source in COLLECTORS if sources is None else sources:
        remaining = total_seconds - (clock() - start)
        if remaining <= 0:
            batches.append(failed(source, "collection_budget_exhausted", 0, attempted=False))
            continue
        # The worker deadline covers all fallback endpoints, retries, parsing and DNS.
        try:
            records, health = run(source, min(source_seconds, remaining))
            validate_batch(source, records, health)
            batches.append((records, health))
        except Exception as exc:
            batches.append(failed(source, "collector_exception", 0, detail=type(exc).__name__))
    # Let every source have its first attempt before recovering only unhealthy
    # targeted sources. Recovery never repeats healthy inputs or rewrites history.
    for index, (records, health) in enumerate(batches):
        source = health["source"]
        if source not in RECOVERY_SECONDS or health["status"] == "ok":
            continue
        duration = health.get("duration_seconds", 0)
        budget = min(RECOVERY_SECONDS[source], source_seconds - duration,
                     total_seconds - (clock() - start))
        initial = {"status": health["status"], "checks": health["checks"],
                   "records": len(records), "coverage_issues": health.get("coverage_issues", []),
                   "execution_error": health.get("execution_error")}
        if budget <= 0 or not health.get("attempted", True):
            health["recovery"] = {"decision": "not_attempted_budget", "initial": initial}
            continue
        try:
            recovered, retry_health = run(source, budget)
            validate_batch(source, recovered, retry_health)
        except Exception as exc:
            recovered, retry_health = failed(source, "collector_exception", 0, detail=type(exc).__name__)
        retry = {"status": retry_health["status"], "checks": retry_health["checks"],
                 "records": len(recovered), "coverage_issues": retry_health.get("coverage_issues", []),
                 "execution_error": retry_health.get("execution_error")}
        # Keep the better batch. For equal degraded outcomes, retain the batch with
        # more usable records; never combine potentially conflicting offer windows.
        chosen = (STATUS_RANK[retry_health["status"]], len(recovered)) > (STATUS_RANK[health["status"]], len(records))
        selected_records, selected_health = (recovered, retry_health) if chosen else (records, health)
        selected_health["duration_seconds"] = round(duration + retry_health.get("duration_seconds", 0), 3)
        selected_health["recovery"] = {"decision": "replaced" if chosen else "retained_initial",
                                       "initial": initial, "retry": retry, "budget_seconds": budget}
        batches[index] = (selected_records, selected_health)
    for _, health in batches:
        health["coverage_diagnostics_version"] = 1
    return batches


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", choices=tuple(COLLECTORS), required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(levelname)s %(message)s")
    try:
        records, health = COLLECTORS[args.worker](HttpClient())
        validate_batch(args.worker, records, health)
        write_json(args.output, [records, health])
    except Exception as exc:
        LOG.error("%s worker failed: %s", args.worker, type(exc).__name__)
        return 1
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
