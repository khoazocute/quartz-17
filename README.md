# Quartz 17

Scrapes the OptiSigns help center, converts every article to clean Markdown and loads it into a Gemini File Search store, the knowledge base of a support assistant (an OptiBot mini-clone). A daily Docker job keeps the store in sync and uploads only articles that are new or changed.

## Setup

1. Clone this repo and use Python 3.13.
2. Create a virtual environment: `python -m venv .venv`
3. Activate it: `.\.venv\Scripts\Activate.ps1` (Windows) or `source .venv/bin/activate` (macOS/Linux)
4. Install dependencies: `pip install -r requirements.txt`
5. Copy `.env.sample` to `.env` and set `GEMINI_API_KEY` (`API_KEY` also works). `GEMINI_STORE` is optional: without it, the sync finds or creates the store named `quartz-17-help`. `GEMINI_MODEL` sets the answering model (default `gemini-3.5-flash-lite`).

## How to run locally

```sh
python -m unittest discover -s tests -v   # 16 offline tests, no key needed
python main.py --scrape-only              # scrape to Markdown only (docs_md/)
python main.py                            # scrape + delta sync to Gemini
python main.py --all                      # same, for the whole catalog
python main.py --ask                      # ask "How do I add a YouTube video?"
```

`main.py` is the single entry point used locally, in Docker and by the daily job. A sync prints one line per article (`added`, `updated`, `skipped` or `FAILED`), then a summary, and saves the counts to `reports/last-run.json`.

## Data source

- Articles come from the Zendesk Help Center API (`/api/v2/help_center/articles.json`), following `next_page` until the end: **399 articles** on 2026-12-24.
- By default the sync indexes the first 30 articles plus the YouTube guide (31 articles, 157 parts), and keeps every article already in the store. `--all` indexes the whole catalog.
- Cleaning: scripts, styles, navigation, footers, forms and ad blocks are removed; images become their alt text. Headings, relative links, code blocks and anchors are kept.
- Each article is saved as `docs_md/<id>-<slug>.md`, starting with its title and an `Article URL:` line used for citations:

```
# How to Use YouTube with OptiSigns

Article URL: https://support.optisigns.com/hc/en-us/articles/360051014713-How-to-Use-YouTube-with-OptiSigns

### In this article, we'll show how to display a YouTube video or Short on your digital signs with OptiSigns.
```

## Daily sync / delta detection

There is no local state file. The store itself is the state: every part is uploaded with the display name `q17-<article id>-<sha256 of the Markdown>-<part>.md`. On each run the job lists the store and compares:

- All parts of the article exist and are active: **skipped**.
- The article is not in the store: its parts are uploaded, **added**.
- The hash changed: the new parts are uploaded first; the old version is deleted only after every new part is confirmed active, **updated**.
- An upload fails: **failed**. The old version stays, the run continues with the next article, and exits 1 so the daily job is flagged.

Because the state lives in the store, a fresh GitHub Actions runner gets the same result as a local run.

First run, into an empty store, on [GitHub Actions](https://github.com/khoazocute/quartz-17/actions/runs/51607368710):

```
...
[29/31] added    Connect Google Meet Hardware to OptiSigns Digital Signage  (4 parts uploaded)
[30/31] added    Connect Microsoft Teams Rooms to OptiSigns Digital Signage  (7 parts uploaded)
[31/31] added    How to Use YouTube with OptiSigns  (4 parts uploaded)

=== Sync summary ===
Added           31
Updated         0
Skipped         0
Failed          0
Files embedded  157
Chunks embedded 157
Status: ok  (saved to reports/last-run.json)
```

Second run, right after, in a fresh local Docker container with no local state:

```
Store: fileSearchStores/quartz17help-tldaod6de9a6
Fetched 399 articles; 31 selected, 157 parts, Markdown in docs_md/
[ 1/31] skipped  How to Use Trash to Restore Deleted Content
...
[31/31] skipped  How to Use YouTube with OptiSigns

=== Sync summary ===
Added           0
Updated         0
Skipped         31
Failed          0
Files embedded  0
Chunks embedded 0
Status: ok  (saved to reports/last-run.json)
```

All 31 articles were recognised from the store alone, so nothing was uploaded twice.

## Chunking strategy

Paragraphs are packed into parts of at most **420 words**. Every part repeats the article title and `Article URL:`, so whichever chunk the model retrieves, it can cite its source. Blank lines inside fenced code blocks do not split the block. Each part is uploaded with Gemini's whitespace chunking (`max_tokens_per_chunk: 500`, `max_overlap_tokens: 0`), so one part becomes one chunk.

Why a custom split instead of Gemini's default:

- With the default, a chunk from the middle of a long article carries no title or URL, and the assistant cannot cite it reliably.
- Knowing the parts in advance makes the chunk count loggable and lets an interrupted run resume part by part.

The summary logs both counts: `Files embedded` (parts uploaded) and `Chunks embedded`. Gemini does not expose its internal chunk count, so this is the application-level count.

## Docker

```sh
docker build -t quartz-17 .
docker run --rm -e API_KEY=... quartz-17          # or: --env-file .env
```

The container runs one sync and exits 0; its verified output is the second run above. The image runs as a non-root user, and the daily job runs the tests inside it before syncing.

## Daily job logs

Deployed with GitHub Actions ([`.github/workflows/daily.yml`](.github/workflows/daily.yml)), scheduled daily at 01:17 UTC (`cron: '17 1 * * *'`), with a manual trigger (`workflow_dispatch`). Each run builds the image, runs the tests in it, runs the sync with the `GEMINI_API_KEY` secret and keeps `reports/last-run.json` as an artifact for 14 days.

First manual run: https://github.com/khoazocute/quartz-17/actions/runs/51607368710
Status: success in 2m 53s, 31 added, 157 chunks embedded, 0 failed.

![GitHub Actions run](screenshots/actions-run.png)

## Screenshot

Sanity check: asking "How do I add a YouTube video?" with [the system prompt](prompt.txt) and the same store:

![Assistant answer with citation](screenshots/youtube-answer.png)

Five bullets from the uploaded docs, ending with the cited `Article URL:` of the YouTube guide.

## Tests

16 offline tests (`tests/test_extensions.py`) use mocks, so they need no key:

- **Citations:** at most 3 `Article URL:` lines, no invented sources.
- **Conversion:** headings, links, code and anchors survive; navigation is removed; parts stay within 420 words and keep their header.
- **Delta sync:** unchanged articles are skipped on a fresh runner; old versions are deleted only after the replacement is active; a failure keeps the old copy and does not stop other articles; unrelated documents are never deleted.

## Known limitations

- Articles deleted from the help center stay in the store.
- Old files in `docs_md/` are not pruned.
- "First 30 articles" follows the order the API returns.
