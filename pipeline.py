"""Fetch Zendesk articles, write clean Markdown and split it into cited parts."""
from hashlib import sha256
from html import escape
from pathlib import Path
import re
import time

from bs4 import BeautifulSoup
from markdownify import markdownify
import requests

API = "https://support.optisigns.com/api/v2/help_center/articles.json"
OUTPUT_DIR = "docs_md"
YOUTUBE = 360051014713
MAX_WORDS = 420


def fetch_all_articles():
    """Follow Zendesk's next_page links until the catalog ends."""
    articles = []
    url = API
    while url:
        response = requests.get(url, params={"per_page": 100} if url == API else None, timeout=30)
        response.raise_for_status()
        page = response.json()
        articles.extend(page["articles"])
        url = page["next_page"]
    print(f"Fetched {len(articles)} articles", flush=True)
    return articles


def slugify(title):
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")


def fetch():
    for attempt in range(3):
        try:
            return fetch_all_articles()
        except (requests.RequestException, ValueError, KeyError):
            if attempt == 2:
                raise
            time.sleep(15 * (attempt + 1))


def select(rows, tracked=(), full=False):
    available = {int(r["id"]): r for r in rows if r.get("body") and not r.get("draft")}
    if len(available) < 30 or YOUTUBE not in available:
        raise ValueError("Expected at least 30 articles and the YouTube guide")
    keep = set(list(available)[:30]) | {YOUTUBE} | set(tracked)
    return {k: v for k, v in available.items() if full or k in keep}


def write_documents(rows):
    folder = Path(OUTPUT_DIR)
    folder.mkdir(exist_ok=True)
    documents = {}
    for key, row in rows.items():
        soup = BeautifulSoup(row["body"], "html.parser")
        for tag in soup.select("script,style,nav,footer,form,.ad,.ads,.advertisement,[role=navigation]"):
            tag.decompose()
        for image in soup.find_all("img"):
            alt = image.get("alt", "").strip()
            image.replace_with(alt if not re.search(r"\.(png|jpg|gif|webp)$", alt, re.I) else "")
        # Protect fragment targets from Markdown escaping during conversion.
        targets = []
        for anchor in soup.select("a[name]:not([href])"):
            targets.append(escape(anchor["name"], quote=True))
            anchor.insert_before(f"Q17ANCHOR{len(targets)-1}Q17END")
            anchor.unwrap()
        body = f"Article URL: {row['html_url']}\n\n" + markdownify(str(soup), heading_style="ATX")
        for n, target in enumerate(targets):
            body = body.replace(f"Q17ANCHOR{n}Q17END", f'<a name="{target}"></a>')
        doc = f"# {row['title'].strip()}\n\n" + body.strip("\n") + "\n"
        if len(doc.split("\n\n", 2)) < 3:
            raise ValueError(f"Empty Markdown for article {key}")
        # A short, collision-free name keeps Windows paths valid.
        stem = f"{key}-{slugify(row['title'])[:64]}".rstrip("-")
        (folder / f"{stem}.md").write_text(doc, encoding="utf-8", newline="\n")
        documents[key] = doc
    return documents


def paragraphs(body):
    """A blank line inside fenced code is part of the example."""
    lines = []
    fenced = False
    for line in body.splitlines():
        if line.strip().startswith("```"):
            fenced = not fenced
        if line.strip() or fenced:
            lines.append(line)
        elif lines:
            yield "\n".join(lines)
            lines.clear()
    if lines:
        yield "\n".join(lines)


def split_document(doc):
    """Pack paragraphs. Preserve line breaks within paragraphs and repeat citations."""
    title, url, body = doc.split("\n\n", 2)
    header = f"{title}\n\n{url}\n\n"
    budget = MAX_WORDS - len(header.split())
    if budget < 20:
        raise ValueError("Oversized title or URL")
    current = ""
    for block in paragraphs(body):
        if not block.strip():
            continue
        if current and len(current.split()) + len(block.split()) > budget:
            yield header + current
            current = ""
        while len(block.split()) > budget:
            end = next(m.end() for i, m in enumerate(re.finditer(r"\S+", block), 1) if i == budget)
            yield header + block[:end]
            block = block[end:].lstrip()
        current = (current + "\n\n" + block).strip("\n")
    if current:
        yield header + current


def plan(documents):
    result = {}
    for key, text in documents.items():
        version = sha256(f"v1:{MAX_WORDS}:{text}".encode()).hexdigest()
        parts = {f"q17-{key}-{version}-{i}.md": part
                 for i, part in enumerate(split_document(text))}
        if not parts:
            raise ValueError(f"Missing text in article {key}")
        result[key] = parts
    return result
