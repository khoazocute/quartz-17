"""Index only this project's documents and recover state from the remote store."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import os
from pathlib import Path
import re
import time

STORE = "quartz-17-help"
NAME = re.compile(r"q17-(\d+)-[a-f0-9]{64}-\d+\.md")
ARTICLE = re.compile(r"https://support\.optisigns\.com/hc/[\w-]+/articles/\d+[^)\s<>\]]*")


def format_answer(text):
    """Use only support URLs already present in the model's response."""
    urls = list(dict.fromkeys(url.rstrip(".,;:*") for url in ARTICLE.findall(text)))
    if not urls:
        return text
    body = []
    for line in text.splitlines():
        if ARTICLE.search(line):
            label = line.lstrip(" -*#").lower()
            if label.startswith(("article url:", "source:", "for more details,", "for more information,")):
                continue
            line = re.sub(r"\[([^\]]+)\]\((" + ARTICLE.pattern + r")\)", r"\1", line)
            line = ARTICLE.sub("", line).rstrip()
        body.append(line)
    sources = "\n".join("Article URL: " + url for url in urls[:3])
    return ("\n".join(body).strip() + "\n\n" + sources).strip()


def connect(create=True):
    if not os.getenv("GEMINI_API_KEY"):
        if not os.getenv("API_KEY"):
            raise ValueError("Set GEMINI_API_KEY or use --scrape-only")
        os.environ["GEMINI_API_KEY"] = os.environ["API_KEY"]
    from google import genai
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    service = client.file_search_stores
    name = os.getenv("GEMINI_STORE")
    if not name:
        matches = [s.name for s in service.list() if s.display_name == STORE]
        if len(matches) > 1:
            raise ValueError("Select one store with GEMINI_STORE")
        if matches:
            name = matches[0]
        elif create:
            name = service.create(config={"display_name": STORE,
                "embedding_model": "models/gemini-embedding-2"}).name
        else:
            raise ValueError("Run the sync before asking a question")
    if not re.fullmatch(r"fileSearchStores/[a-z0-9-]+", name):
        raise ValueError("GEMINI_STORE must be a fileSearchStores/... ID")
    return GeminiStore(client, name)


class GeminiStore:
    def __init__(self, client, name):
        self.client = client
        self.name = name
        self.service = client.file_search_stores

    def inventory(self):
        result = defaultdict(list)
        for item in self.service.documents.list(parent=self.name):
            match = NAME.fullmatch(item.display_name or "")
            if match:
                if item.state == "STATE_PENDING":
                    item = self.wait(item)
                result[int(match[1])].append(item)
        return result

    def wait(self, item):
        deadline = time.monotonic() + 180
        while item.state == "STATE_PENDING" and time.monotonic() < deadline:
            time.sleep(2)
            item = self.service.documents.get(name=item.name)
        if item.state == "STATE_PENDING":
            raise TimeoutError("Gemini document is still processing")
        return item

    def upload(self, filename, text):
        config = {"display_name": filename, "mime_type": "text/markdown",
                  "chunking_config": {"white_space_config": {
                      "max_tokens_per_chunk": 500, "max_overlap_tokens": 0}}}
        op = self.service.upload_to_file_search_store(
            file=BytesIO(text.encode()), file_search_store_name=self.name, config=config)
        deadline = time.monotonic() + 180
        while not op.done and time.monotonic() < deadline:
            time.sleep(2)
            op = self.client.operations.get(op)
        if not op.done or op.error or not op.response or not op.response.document_name:
            raise RuntimeError(f"Gemini did not confirm {filename}")
        item = self.wait(self.service.documents.get(name=op.response.document_name))
        if item.state != "STATE_ACTIVE" or item.display_name != filename:
            raise RuntimeError(f"Indexing failed for {filename}")

    def remove(self, item):
        if not item.name.startswith(self.name + "/documents/") or not NAME.fullmatch(item.display_name):
            raise ValueError("Refusing to remove an unrelated document")
        self.service.documents.delete(name=item.name, config={"force": True})

    def ask(self, question):
        answer = self.client.interactions.create(
            model=os.getenv("GEMINI_MODEL") or "gemini-3.5-flash-lite",
            input=question, system_instruction=Path("prompt.txt").read_text(encoding="utf-8").strip(),
            tools=[{"type": "file_search", "file_search_store_names": [self.name]}],
            store=False)
        text = "\n".join(block.text for step in answer.steps if step.type == "model_output"
                         for block in step.content if block.type == "text")
        if not text:
            raise RuntimeError("No answer returned")
        return format_answer(text)


def sync(store, before, jobs, report):
    with ThreadPoolExecutor(max_workers=5) as pool:
        for index, (key, parts) in enumerate(jobs.items(), 1):
            sync_article(store, before, key, parts, report, pool)
            if len(jobs) > 1:
                print(f"[{index}/{len(jobs)}] {key}   added={report['added']} "
                      f"updated={report['updated']} skipped={report['skipped']} "
                      f"indexed={report['files_embedded']}", flush=True)


def sync_article(store, before, key, parts, report, pool):
    current = set()
    old = []
    for doc in before.get(key, []):
        name = doc.display_name
        if name in parts and doc.state == "STATE_ACTIVE" and name not in current:
            current.add(name)
        else:
            old.append(doc)
    missing = parts.keys() - current
    # Finish the current article before advancing. Count only confirmed uploads.
    pending = [pool.submit(store.upload, name, parts[name]) for name in sorted(missing)]
    failure = None
    for task in pending:
        try:
            task.result()
        except Exception as error:
            failure = error
        else:
            report["files_embedded"] += 1
            report["app_chunks_embedded"] += 1
    if failure:
        raise failure
    # An interrupted upload leaves the old version intact for the next run.
    for item in old:
        store.remove(item)
    if missing:
        report["updated" if before.get(key) else "added"] += 1
    else:
        report["skipped"] += 1
