# Quartz 17

Scrapes a public support knowledge base, converts each article to clean Markdown and syncs it into a Gemini File Search store, the knowledge base for a support assistant. A daily Docker job keeps the store up to date and uploads only new or changed articles.

## Setup

1. Use Python 3.13 and create a virtual environment: `python -m venv .venv`, then activate it (`.\.venv\Scripts\Activate.ps1` on Windows, `source .venv/bin/activate` elsewhere).
2. `pip install -r requirements.txt`
3. Copy `.env.sample` to `.env` and set `GEMINI_API_KEY` (`API_KEY` also works). `GEMINI_STORE` is optional: without it, the sync finds or creates the store named `quartz-17-help`. `GEMINI_MODEL` sets the answering model (default `gemini-3.5-flash-lite`).

## How to run locally

```sh
python -m unittest discover -s tests -v   # 16 offline tests, no key needed
python main.py --scrape-only              # Markdown only, written to docs_md/
python main.py                            # scrape + delta sync to Gemini
python main.py --all                      # sync the whole catalog
python main.py --ask                      # asks "How do I add a YouTube video?"
```

A sync prints one line per article (`added`, `updated`, `skipped` or `FAILED`) and a summary, and writes the counts to `reports/last-run.json`.

## Data source

Articles come from the Zendesk Help Center API (`/api/v2/help_center/articles.json`, paginated). Scripts, styles, navigation, forms and ads are removed, and images are replaced by their alt text. Headings, relative links, code blocks and anchors are kept. Each file is saved as `docs_md/<id>-<slug>.md` and starts with the title and an `Article URL:` line. By default the sync covers the first 30 articles, the YouTube guide and every article already in the store; `--all` covers the whole catalog (399 articles on 2026-12-24).

## Daily sync / delta detection

The store itself holds the state, so a fresh cloud runner needs no local state file. Every part is uploaded as `q17-<article id>-<sha256 of the Markdown>-<part>.md`. On each run:

- All parts of an article already exist and are active: **skipped**.
- The article is new: its parts are uploaded and it counts as **added**.
- The content changed: new parts are uploaded, and the old version is deleted only after every new part is confirmed active, so it counts as **updated**. A failed run leaves the old version in place, and the next run resumes from the parts that already finished.
- An upload fails: the article counts as **failed**, keeps its old version and the run continues with the next article. The run then exits 1, so the daily job is marked as failed.

A sync that completed an earlier interrupted run (5 articles were already indexed), then an immediate second run:

```
{"articles": 31, "planned_chunks": 157, "added": 24, "updated": 2, "skipped": 5, "files_embedded": 124, "status": "ok"}
{"articles": 31, "planned_chunks": 157, "added": 0,  "updated": 0, "skipped": 31, "files_embedded": 0,  "status": "ok"}
```

## Chunking strategy

Paragraphs are packed into parts of at most 420 words. Every part repeats the article title and URL, so any retrieved chunk can be cited. Fenced code blocks are never split at blank lines. Each part is uploaded with Gemini's whitespace chunking (500 tokens, no overlap), so one part becomes one chunk. The log reports `files_embedded` and `app_chunks_embedded`: Gemini does not expose its internal chunk count.

## Docker

```sh
docker build -t quartz-17 .
docker run --rm -e API_KEY=... quartz-17   # runs one sync and exits 0
```

## Daily job logs

[GitHub Actions](.github/workflows/daily.yml) runs daily at 01:17 UTC and can also be started manually. It builds the image, runs the tests inside it, runs the sync and keeps `last-run.json` as a run artifact for 14 days. To enable it on a fork, add the repository secret `GEMINI_API_KEY` and, optionally, the variable `GEMINI_STORE`.

TODO: link to the latest run.

## Screenshot

Asking "How do I add a YouTube video?" in AI Studio with [the system prompt](prompt.txt) and the same store:

![AI Studio answer with citation](screenshots/youtube-answer.png)

## Known limitations

- Articles deleted from the help center stay in the store.
- Old files in `docs_md/` are not pruned.
- "First 30 articles" follows the order the API returns.
