"""Run a single sync, a no-key scrape, or ask the assistant one question."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

from dotenv import load_dotenv

from gemini_store import connect, describe, sync
from pipeline import fetch, plan, select, write_documents

QUESTION = "How do I add a YouTube video?"


def main():
    load_dotenv()
    # Titles can hold characters a redirected Windows console cannot encode.
    sys.stdout.reconfigure(errors="replace")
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

    report = dict(mode="scrape" if args.scrape_only else "sync", status="failed", added=0,
                  updated=0, skipped=0, failed=0, files_embedded=0, app_chunks_embedded=0)
    try:
        rows = fetch()
        report["fetched"] = len(rows)
        store = None if args.scrape_only else connect()
        if store:
            report["store"] = store.name
            print(f"Store: {store.name}")
        inventory = store.inventory() if store else {}
        selected = select(rows, inventory, args.all)
        jobs = plan(write_documents(selected))
        report.update(articles=len(jobs), planned_chunks=sum(len(parts) for parts in jobs.values()))
        print(f"Fetched {len(rows)} articles; {len(jobs)} selected, "
              f"{report['planned_chunks']} parts, Markdown in docs_md/", flush=True)
        if store:
            sync(store, inventory, jobs, report)
        report["status"] = "partial" if report["failed"] else "ok"
        return 1 if report["failed"] else 0
    except Exception as error:
        print("Run failed:", describe(error), file=sys.stderr)
        return 1
    finally:
        report["finished_utc"] = datetime.now(timezone.utc).isoformat()
        Path("reports").mkdir(exist_ok=True)
        Path("reports/last-run.json").write_text(json.dumps(report, sort_keys=True) + "\n", encoding="utf-8")
        print()
        if report["mode"] == "sync":
            print("=== Sync summary ===")
            for label in ("added", "updated", "skipped", "failed"):
                print(f"{label.capitalize():<16}{report[label]}")
            print(f"{'Files embedded':<16}{report['files_embedded']}")
            print(f"{'Chunks embedded':<16}{report['app_chunks_embedded']}")
        print(f"Status: {report['status']}  (saved to reports/last-run.json)")


if __name__ == "__main__":
    sys.exit(main())
