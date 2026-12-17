from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from auth import AdminPermissionError, AuthError, AuthManager
from book_agent import (
    BookWriterAgent,
    clean_chapter_prose,
    extract_json_object,
    list_saved_books,
    load_book_from_json,
    save_book_to_disk,
)
from claude_client import ClaudeClient
from cover_generator import generate_cover_png
from exporters import (
    export_cover_png,
    export_docx,
    export_epub,
    export_markdown,
    export_pdf,
    export_publishing_kit,
)
from models import BookConfig


class FakeClaudeClient:
    """Deterministic fake ClaudeClient for offline end-to-end tests."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int = 4096,
        temperature: float = 0.75,
        stream_callback=None,
    ) -> str:
        self.calls.append({"system": system_prompt, "user": user_prompt})
        if "Return ONLY a single valid JSON object" in system_prompt:
            return """```json
{
  "title": "The Clockwork Bakery & Friends",
  "subtitle": "A Tale of Brass Gears & Warm Bread",
  "book_type": "Fiction",
  "genre": "Middle Grade Fantasy",
  "tone_guide": "Warm, whimsical, briskly paced third-person narration.",
  "story_premise": "Young Leo discovers an underground brass city powered by yeast and gears beneath his grandfather's bakery.",
  "characters_or_themes": "Leo (curious apprentice), Grandpa Arthur (secret inventor), Pip (clockwork sparrow).",
  "dedication": "For every curious reader & dreamer.",
  "blurb": "Beneath the floorboards of Cinnamon & Time Bakery lies a hidden world.<br>Can Leo save the clockwork city before midnight?",
  "keywords": ["clockwork fantasy", "kids adventure", "magical bakery", "middle grade", "secret city", "steampunk kids", "family story"],
  "categories": ["Children's Fantasy & Magic", "Children's Action & Adventure"],
  "chapters": [
    {
      "number": 1,
      "title": "The Ticking Floorboard",
      "summary": "Leo hears a rhythmic ticking under the flour bins.",
      "key_beats": ["Morning rush at the bakery", "A loose brass tile", "Finding the spiral stair"]
    },
    {
      "number": 2,
      "title": "The City of Brass & Crust",
      "summary": "Leo meets Pip and learns the Great Mainspring is slowing down.",
      "key_beats": ["Descending into the cavern", "Meeting Pip", "Restarting the gearheart"]
    }
  ]
}
```"""
        if "Author & Publisher Note" in system_prompt:
            return "Thank you for reading this magical adventure from Krushi Books. May curiosity guide your days!"

        prose = (
            "Chapter 1: The Ticking Floorboard\n\n"
            "At five in the morning, the bakery smelled of cardamom & toasted oats. "
            "Leo knelt beside the *ancient* flour chest and pressed his ear to the floorboards.\n\n"
            "* * *\n\n"
            "Down below, something tiny clicked—a **golden** gear turning <steady and true>."
        )
        if stream_callback:
            stream_callback(prose[:40])
            stream_callback(prose)
        return prose


class TestBookAgentAndExporters(unittest.TestCase):
    def test_extract_json_tolerates_fences_and_trailing_commas(self) -> None:
        raw = 'Here is the plan:\n```json\n{"title": "Test", "chapters": [{"number": 1,},],}\n```'
        parsed = extract_json_object(raw)
        self.assertEqual(parsed["title"], "Test")
        self.assertEqual(len(parsed["chapters"]), 1)

    def test_clean_chapter_prose_strips_duplicate_header(self) -> None:
        raw = "Chapter 1: The Ticking Floorboard\n\nThe morning air was crisp."
        cleaned = clean_chapter_prose(raw, 1, "The Ticking Floorboard")
        self.assertEqual(cleaned, "The morning air was crisp.")

    def test_end_to_end_pipeline_and_exports(self) -> None:
        fake_client = FakeClaudeClient()
        agent = BookWriterAgent(fake_client)  # type: ignore[arg-type]
        config = BookConfig(
            topic="A boy finds a clockwork city beneath a bakery",
            target_reader="Kids (Ages 5–8)",
            brand_name="Krushi Books",
            author_name="A. Author",
            chapter_count=2,
            words_per_chapter=600,
            trim_size="6x9",
        )

        stages: list[str] = []
        streamed: list[int] = []
        book = agent.generate_full_book(
            config=config,
            on_stage=lambda msg, _: stages.append(msg),
            on_chapter_stream=lambda ch_num, _: streamed.append(ch_num),
        )

        self.assertEqual(book.blueprint.title, "The Clockwork Bakery & Friends")
        self.assertEqual(len(book.chapters), 2)
        self.assertGreater(book.total_words, 20)
        self.assertTrue(len(stages) >= 4)
        self.assertIn(1, streamed)
        self.assertIn(2, streamed)

        # 0. Cover PNG validation
        cover_bytes = export_cover_png(book)
        self.assertTrue(cover_bytes.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertGreater(len(cover_bytes), 5000)

        # 1. EPUB validation (includes embedded cover)
        epub_bytes = export_epub(book, cover_png=cover_bytes)
        with zipfile.ZipFile(io.BytesIO(epub_bytes), "r") as zf:
            names = zf.namelist()
            self.assertEqual(names[0], "mimetype")
            self.assertEqual(zf.read("mimetype"), b"application/epub+zip")
            self.assertIn("OEBPS/images/cover.png", names)
            for xml_name in [
                "META-INF/container.xml",
                "OEBPS/content.opf",
                "OEBPS/toc.ncx",
                "OEBPS/nav.xhtml",
                "OEBPS/cover.xhtml",
                "OEBPS/title.xhtml",
                "OEBPS/copyright.xhtml",
                "OEBPS/chapter_01.xhtml",
                "OEBPS/chapter_02.xhtml",
                "OEBPS/about.xhtml",
            ]:
                self.assertIn(xml_name, names)
                ET.fromstring(zf.read(xml_name))
            ncx_root = ET.fromstring(zf.read("OEBPS/toc.ncx"))
            for content_el in ncx_root.findall(".//{http://www.daisy.org/z3986/2005/ncx/}content"):
                self.assertTrue(content_el.attrib["src"].endswith(".xhtml"))
            ch1_html = zf.read("OEBPS/chapter_01.xhtml").decode("utf-8")
            self.assertIn("<em>ancient</em>", ch1_html)
            self.assertIn("<strong>golden</strong>", ch1_html)
            self.assertIn("&lt;steady and true&gt;", ch1_html)

        # 2. PDF validation across trim sizes
        for trim in ("6x9", "5.5x8.5", "A5"):
            book.trim_size = trim
            pdf_bytes = export_pdf(book)
            self.assertTrue(pdf_bytes.startswith(b"%PDF-"))
            self.assertGreater(len(pdf_bytes), 2000)

        # 3. DOCX validation (includes embedded cover)
        book.trim_size = "6x9"
        docx_bytes = export_docx(book, cover_png=cover_bytes)
        with zipfile.ZipFile(io.BytesIO(docx_bytes), "r") as zf:
            names = zf.namelist()
            self.assertIn("word/media/cover.png", names)
            for req in [
                "[Content_Types].xml",
                "_rels/.rels",
                "word/_rels/document.xml.rels",
                "word/styles.xml",
                "word/footer1.xml",
                "word/document.xml",
            ]:
                self.assertIn(req, names)
                ET.fromstring(zf.read(req))
            doc_xml = zf.read("word/document.xml").decode("utf-8")
            self.assertIn("The Clockwork Bakery &amp; Friends", doc_xml)
            self.assertIn("cardamom &amp; toasted oats", doc_xml)

        # 4. Markdown & Publishing Kit
        md_text = export_markdown(book).decode("utf-8")
        self.assertIn("# The Clockwork Bakery & Friends", md_text)
        kit_text = export_publishing_kit(book).decode("utf-8")
        self.assertIn("KRUSHI BOOKS", kit_text)
        self.assertIn("clockwork fantasy", kit_text)

        # 5. Save & Load round-trip
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            saved_dir = save_book_to_disk(book, base)
            loaded = load_book_from_json(saved_dir / "book.json")
            self.assertEqual(loaded.blueprint.title, book.blueprint.title)
            self.assertEqual(len(loaded.chapters), 2)
            saved_list = list_saved_books(base)
            self.assertEqual(len(saved_list), 1)

    def test_openai_compatible_client_blocking_and_streaming(self) -> None:
        client = ClaudeClient(
            api_key="test-key",
            model="anthropic/claude-sonnet-4.5",
            provider_mode="openai",
            base_url="https://example-gateway.test/v1/",
        )
        self.assertEqual(client.endpoint_url, "https://example-gateway.test/v1/chat/completions")
        self.assertEqual(client._headers()["Authorization"], "Bearer test-key")

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "choices": [{"message": {"content": "Hello from OpenAI-compatible Claude!"}}]
        }
        with patch("claude_client.requests.post", return_value=mock_resp) as post_mock:
            out = client.generate("sys", "usr")
            self.assertEqual(out, "Hello from OpenAI-compatible Claude!")
            called_json = post_mock.call_args.kwargs["json"]
            self.assertEqual(called_json["messages"][0]["role"], "system")
            self.assertEqual(called_json["messages"][1]["role"], "user")

        stream_resp = MagicMock()
        stream_resp.status_code = 200
        stream_resp.__enter__.return_value = stream_resp
        stream_resp.iter_lines.return_value = [
            'data: {"choices": [{"delta": {"content": "Once "}}]}',
            'data: {"choices": [{"delta": {"content": "upon a time."}}]}',
            "data: [DONE]",
        ]
        streamed: list[str] = []
        with patch("claude_client.requests.post", return_value=stream_resp):
            out_stream = client.generate("sys", "usr", stream_callback=streamed.append)
            self.assertEqual(out_stream, "Once upon a time.")
            self.assertEqual(streamed, ["Once ", "Once upon a time."])

    def test_auth_manager_admin_only_account_creation(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            auth = AuthManager(Path(tmpdir) / "users.db")
            seeded = auth.ensure_initial_admin()
            self.assertIsNotNone(seeded)
            admin_user = auth.authenticate("admin", "Admin@1234")
            self.assertEqual(admin_user.role, "admin")

            # Wrong password fails
            with self.assertRaises(AuthError):
                auth.authenticate("admin", "wrong-pw")

            # Admin creates a regular user account
            standard_user = auth.create_user_by_admin(
                acting_admin_id=admin_user.id,
                username="author1",
                email="author1@brand.com",
                password="secretPassword1",
                role="user",
            )
            self.assertEqual(standard_user.role, "user")

            # Regular user can log in
            logged_in_user = auth.authenticate("author1", "secretPassword1")
            self.assertEqual(logged_in_user.id, standard_user.id)

            # Regular user CANNOT create accounts or list/manage users
            with self.assertRaises(AdminPermissionError):
                auth.create_user_by_admin(
                    acting_admin_id=standard_user.id,
                    username="hacker",
                    email="hacker@brand.com",
                    password="password123",
                    role="admin",
                )
            with self.assertRaises(AdminPermissionError):
                auth.list_users_by_admin(standard_user.id)

            # Non-existent acting ID also blocked
            with self.assertRaises(AdminPermissionError):
                auth.create_user_by_admin(
                    acting_admin_id=9999,
                    username="ghost",
                    email="ghost@brand.com",
                    password="password123",
                )

            # Admin can deactivate a user and login is blocked
            auth.set_user_active_by_admin(admin_user.id, standard_user.id, False)
            with self.assertRaises(AuthError):
                auth.authenticate("author1", "secretPassword1")

            # Reactivate + reset password
            auth.set_user_active_by_admin(admin_user.id, standard_user.id, True)
            auth.reset_password_by_admin(admin_user.id, standard_user.id, "newPass999")
            self.assertEqual(auth.authenticate("author1@brand.com", "newPass999").username, "author1")

            # Admin cannot delete the last admin
            with self.assertRaises(AuthError):
                auth.delete_user_by_admin(admin_user.id, admin_user.id)

            # Admin can update own password
            auth.change_own_password(admin_user.id, "Admin@1234", "BetterAdmin!99")
            self.assertFalse(auth.has_only_default_admin_password())
            self.assertEqual(auth.authenticate("admin", "BetterAdmin!99").role, "admin")


if __name__ == "__main__":
    unittest.main()
