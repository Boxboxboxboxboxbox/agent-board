"""Tests for images in the master agent chat.

Run with:
    .venv/bin/python tests/test_chat_images.py -v
"""

from __future__ import annotations

import base64
import os
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_owned import MasterServiceTestCase, board, ms  # noqa: E402

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


class ChatImageTest(MasterServiceTestCase):
    def setUp(self):
        super().setUp()
        self.uploads = self.home / "uploads"
        self.project = self.home / "project"
        self.project.mkdir()
        self.shot = self.project / "my shot (1).png"
        self.shot.write_bytes(PNG)

    def attach(self, text):
        return ms.attach_chat_images(text, self.uploads, self.project)

    def stored(self, text):
        match = re.search(r"\]\(/uploads/([^)]+)\)", text)
        self.assertIsNotNone(match, text)
        return self.uploads / match.group(1)

    def test_local_images_are_copied_into_uploads(self):
        for target in (str(self.shot), self.shot.name, f"<{self.shot}>", self.shot.as_uri(),
                       f'{self.shot} "title"'):
            out = self.attach(f"Look:\n![The map]({target})\nDone")
            stored = self.stored(out)
            self.assertEqual(stored.read_bytes(), PNG)
            self.assertTrue(out.startswith("Look:\n![The map](/uploads/"), out)
            self.assertTrue(out.endswith(")\nDone"), out)
        self.shot.unlink()
        self.assertEqual(len(list(self.uploads.iterdir())), 1)
        self.assertEqual(stored.read_bytes(), PNG)

    def test_existing_uploads_are_reused(self):
        self.uploads.mkdir()
        (self.uploads / "abc-old.png").write_bytes(PNG)
        for target in ("/uploads/abc-old.png", str(self.uploads / "abc-old.png"),
                       (self.uploads / "abc-old.png").as_uri()):
            self.assertEqual(self.attach(f"![x]({target})"), "![x](/uploads/abc-old.png)")
        self.assertEqual(len(list(self.uploads.iterdir())), 1)

    def test_unsafe_or_invalid_images_are_refused(self):
        fake = self.project / "fake.png"
        fake.write_text("secret")
        svg = self.project / "x.svg"
        svg.write_text("<svg/>")
        cases = {
            "https://example.com/a.png": "remote",
            "//example.com/a.png": "remote",
            "data:image/png;base64,AAAA": "remote",
            "file://example.com/a.png": "local",
            str(fake): "not a PNG",
            str(svg): "not a PNG",
            str(self.project / "missing.png"): "not found",
            "/uploads/../board.db": "invalid",
            "/uploads/missing.png": "no such image",
        }
        for target, reason in cases.items():
            out = self.attach(f"![x]({target})")
            self.assertIn("image not shown", out, target)
            self.assertIn(reason, out, target)
        self.assertFalse(self.uploads.exists())

    def test_only_allowed_folders_and_size(self):
        outside = self.home / "outside.png"
        outside.write_bytes(PNG)
        link = self.project / "link.png"
        link.symlink_to(outside)
        with mock.patch.object(ms, "chat_image_roots", return_value=[self.project.resolve()]):
            for target in (str(outside), str(link), "../outside.png"):
                self.assertIn("project folder or temp folder", self.attach(f"![x]({target})"))
        with mock.patch.object(ms, "CHAT_IMAGE_MAX_BYTES", 10):
            self.assertIn("8 MB", self.attach(f"![x]({self.shot})"))
        self.assertFalse(self.uploads.exists())

    def test_code_examples_and_limits(self):
        sample = f"`![x]({self.shot})`\n```\n![y]({self.shot})\n```\n"
        self.assertEqual(self.attach(sample), sample)
        many = "\n".join(f"![{i}]({self.shot})" for i in range(ms.CHAT_IMAGE_MAX_PER_REPLY + 1))
        out = self.attach(many)
        self.assertEqual(out.count("](/uploads/"), ms.CHAT_IMAGE_MAX_PER_REPLY)
        self.assertIn("at most", out)

    def test_master_replies_store_images_and_workers_do_not(self):
        self.enable_fake(max_agents=4, per_project=4)
        service = self.make_service()
        master = service.spawn("proj", "room1", "fake", "fake-model", role="master")["handle"]
        worker = service.spawn("proj", "room1", "fake", "fake-model", handle="builder")["handle"]
        prompt = f"![Map]({self.shot})"
        reply = service.prompt(master, prompt)["reply"]
        stored = self.stored(reply)
        self.assertEqual(stored.read_bytes(), PNG)
        self.assertEqual(service.history(master)[-1]["text"], reply)
        self.assertIn(prompt, service.prompt(worker, prompt)["reply"])

    def test_master_instructions_explain_images(self):
        self.assertIn("![caption](", board.MASTER_INSTRUCTIONS)
        intro = ms.agent_first_prompt("master-agent", "room1", role="master", project="proj")
        self.assertIn("![caption](", intro)
        self.assertEqual(self.attach(intro), intro)
        self.assertNotIn("![caption](", ms.agent_first_prompt("builder", "room1"))

    def test_history_reports_uploads_and_symlinks_are_not_served(self):
        self.enable_fake()
        self.uploads.mkdir()
        (self.uploads / "abc-ok.png").write_bytes(PNG)
        os.symlink(self.shot, self.uploads / "abc-link.png")
        with self.running_server() as (base, httpd):
            handle = httpd.master.spawn("proj", "room1", "fake", "fake-model", role="master")["handle"]
            status, data = self.http_request(base, "GET", f"/api/owned/{handle}/history")
            self.assertEqual(status, 200, data)
            self.assertIn(str(self.uploads.resolve()), data["uploads_dirs"])
            status, _ = self.http_request(base, "GET", "/uploads/abc-link.png")
            self.assertEqual(status, 404)
            status, _ = self.http_request(base, "POST", f"/api/owned/{handle}/prompt",
                                          {"text": "x", "attachments": [{"id": "abc-link.png"}]})
            self.assertEqual(status, 400)


if __name__ == "__main__":
    unittest.main()
