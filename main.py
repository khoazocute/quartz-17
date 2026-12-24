"""Run a single sync, a no-key scrape, or ask the assistant one question."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

from dotenv import load_dotenv

from gemini_store import connect, sync
from pipeline import fetch, plan, select, write_documents

QUESTION = "How do I add a YouTube video?"


def main():
    load_dotenv()
    parser = argparse.ArgumentParser()
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--scrape-only", action="store_true")
    modes.add_argument("--ask", nargs="?", const=QUESTION)
    parser.add_argument("--all", action="store_true", help="Include the entire public catalog")
    args = parser.parse_args()
    if args.ask:
        print(f"Question: {args.ask}\n")
        print("Answer:\n" + connect(create=False).ask(args.ask))
        return 0

    report = dict(mode="scrape" if args.scrape_only else "sync", status="failed",
                  added=0, updated=0, skipped=0, files_embedded=0, app_chunks_embedded=0)
    try:
        rows = fetch()
        report["fetched"] = len(rows)
        store = None if args.scrape_only else connect()
        inventory = store.inventory() if store else {}
        selected = select(rows, inventory, args.all)
        jobs = plan(write_documents(selected))
        report.update(articles=len(jobs), planned_chunks=sum(len(parts) for parts in jobs.values()))
        if store:
            report["store"] = store.name
            sync(store, inventory, jobs, report)
        report["status"] = "ok"
        return 0
    except Exception as error:
        # Do not print SDK requests, which may contain credentials.
        print("Sync failed:", type(error).__name__, file=sys.stderr)
        if isinstance(error, (ValueError, RuntimeError, TimeoutError)) and type(error).__module__ == "builtins":
            print(str(error), file=sys.stderr)
        return 1
    finally:
        report["finished_utc"] = datetime.now(timezone.utc).isoformat()
        Path("reports").mkdir(exist_ok=True)
        summary = json.dumps(report, sort_keys=True)
        Path("reports/last-run.json").write_text(summary + "\n", encoding="utf-8")
        print(summary)


if __name__ == "__main__":
    sys.exit(main())
