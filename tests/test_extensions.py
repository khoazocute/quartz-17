import os
from collections import Counter
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from google.genai import types

from gemini_store import GeminiStore, format_answer, sync
from pipeline import MAX_WORDS, YOUTUBE, plan, select, split_document, write_documents

HEADER = "# Tutorial\n\nArticle URL: https://support.optisigns.com/hc/en-us/articles/1\n\n"
STORE = "fileSearchStores/test"


class Citations(unittest.TestCase):
    def test_markdown_links_become_unique_sources(self):
        url = "https://support.optisigns.com/hc/en-us/articles/123-Video"
        text = f"Go to [Apps]({url}).\n\nArticle URL: {url}"
        self.assertEqual(format_answer(text), f"Go to Apps.\n\nArticle URL: {url}")

    def test_does_not_add_unverified_sources(self):
        text = "I could not find this in the uploaded documentation."
        self.assertEqual(format_answer(text), text)

    def test_up_to_three_source_lines(self):
        refs = "\n".join(f"Article URL: https://support.optisigns.com/hc/en-us/articles/{i}"
                         for i in range(5))
        self.assertEqual(format_answer(refs).count("Article URL: "), 3)


def doc(name, state="STATE_ACTIVE"):
    return types.Document(name=STORE + "/documents/test", display_name=name, state=state)


class Conversion(unittest.TestCase):
    def test_preserves_elements(self):
        html = "<nav>menu</nav><h2>Try</h2><a href='../help'>More</a><pre>print(1)</pre>"
        row = dict(title="X", body=html + '<a name="part_a 2"></a>', html_url="/article")
        with TemporaryDirectory() as temp, chdir(temp):
            docs = write_documents({3: row, 4: row})
            self.assertEqual(len(list(Path("docs_md").glob("*.md"))), 2)
            self.assertNotIn("menu", docs[3])
            self.assertIn('<a name="part_a 2"></a>', docs[3])
            for text in ("# X", "## Try", "[More](../help)", chr(96)*3, "Article URL: /article"):
                self.assertIn(text, docs[3])

    def test_tracked_articles_and_youtube_are_always_selected(self):
        rows = [dict(id=k, body="ok") for k in [*range(40), YOUTUBE]]
        self.assertEqual(set(select(rows, [38])), {*range(30), 38, YOUTUBE})
        self.assertEqual(len(select(rows, full=True)), 41)

    def test_incomplete_source(self):
        with self.assertRaises(ValueError):
            select([dict(id=YOUTUBE, body="ok")])

    def test_limits_and_citations(self):
        text = HEADER + "xin chào " * 1000
        pieces = list(split_document(text))
        self.assertGreater(len(pieces), 1)
        self.assertTrue(all(p.startswith(HEADER) and len(p.split()) <= MAX_WORDS for p in pieces))
        self.assertEqual(" ".join(p[len(HEADER):].strip() for p in pieces), text[len(HEADER):].strip())


class Delta(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.store = GeminiStore(self.client, STORE)
        self.parts = plan({1: HEADER + "old content"})
        self.name = next(iter(self.parts[1]))

    def test_new_then_unchanged_on_a_new_runner(self):
        self.store.upload = Mock()
        report = Counter()
        sync(self.store, {}, self.parts, report)
        self.assertEqual(report, Counter(added=1, files_embedded=1, app_chunks_embedded=1))
        self.client.file_search_stores.documents.list.return_value = [doc(self.name), doc("user.md")]
        new = GeminiStore(self.client, STORE)
        report = Counter()
        sync(new, new.inventory(), self.parts, report)
        self.assertEqual(report, Counter(skipped=1))
        self.client.file_search_stores.documents.delete.assert_not_called()

    def test_failed_replacement_preserves_old_copy(self):
        self.store.upload = Mock(side_effect=RuntimeError("error"))
        report = Counter()
        sync(self.store, {1: [doc(self.name)]}, plan({1: HEADER + "new"}), report)
        self.assertEqual(report, Counter(failed=1))
        self.client.file_search_stores.documents.delete.assert_not_called()

    def test_failure_does_not_stop_other_articles(self):
        jobs = plan({1: HEADER + "first", 2: HEADER + "second"})
        bad = next(iter(jobs[1]))

        def upload(name, text):
            if name == bad:
                raise RuntimeError("error")

        self.store.upload = upload
        report = Counter()
        sync(self.store, {}, jobs, report)
        self.assertEqual(report, Counter(failed=1, added=1, files_embedded=1, app_chunks_embedded=1))

    def test_update_removes_only_after_upload(self):
        mock = Mock()
        old = doc(self.name)
        counts = Counter()
        sync(mock, {1: [old]}, plan({1: HEADER + "new"}), counts)
        self.assertEqual([call[0] for call in mock.mock_calls], ["upload", "remove"])
        self.assertEqual(counts["updated"], 1)

    def test_resume_partial(self):
        parts = plan({1: HEADER + "long " * 650})
        existing = next(iter(parts[1]))
        self.store.upload = Mock()
        sync(self.store, {1: [doc(existing)]}, parts, Counter())
        self.store.upload.assert_called_once()

    def test_foreign_file_is_protected(self):
        with self.assertRaises(ValueError):
            self.store.remove(doc("external.md"))

    def test_upload_checks_active_state(self):
        service = self.client.file_search_stores
        service.upload_to_file_search_store.return_value = SimpleNamespace(
            done=True, error=None, response=SimpleNamespace(document_name="doc"))
        service.documents.get.return_value = doc(self.name)
        self.store.upload(self.name, "hello")
        config = types.UploadToFileSearchStoreConfig(
            **service.upload_to_file_search_store.call_args.kwargs["config"])
        self.assertEqual(config.chunking_config.white_space_config.max_tokens_per_chunk, 500)
        service.documents.get.return_value = doc(self.name, "STATE_FAILED")
        with self.assertRaises(RuntimeError):
            self.store.upload(self.name, "hello")

    def test_error_not_counted(self):
        self.client.file_search_stores.upload_to_file_search_store.return_value = SimpleNamespace(
            done=True, error="invalid")
        report = Counter()
        sync(self.store, {}, self.parts, report)
        self.assertEqual(report, Counter(failed=1))

    @patch.dict(os.environ, GEMINI_MODEL="test")
    def test_question_targets_same_store(self):
        self.client.interactions.create.return_value = SimpleNamespace(steps=[
            SimpleNamespace(type="model_output", content=[SimpleNamespace(type="text", text="ok")])])
        self.assertEqual(self.store.ask("Question"), "ok")
        args = self.client.interactions.create.call_args.kwargs
        self.assertEqual(args["tools"][0]["file_search_store_names"], [STORE])
        self.assertEqual(args["system_instruction"], Path("prompt.txt").read_text(encoding="utf-8").strip())
