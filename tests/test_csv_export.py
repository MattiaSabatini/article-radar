"""On-demand CSV downloads stay local and independent of the database and backups."""
import csv
import io
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import app
import db
import feedback
import csv_export
import journallist


class CsvExportTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.data = self.root / "data"
        self.data.mkdir()
        stack.enter_context(patch.object(db, "DB_PATH", self.data / "papers.db"))
        stack.enter_context(patch.object(feedback, "_last_vote", None))
        stack.enter_context(patch("socket.socket.connect", side_effect=AssertionError("unexpected network")))
        db.init()
        self.client = app.app.test_client()
        self.title = 'Città, "A"\nβ'
        stack.enter_context(patch.object(journallist, "FILE", self.data / "journals.csv"))
        with db.db() as c:
            c.execute("INSERT INTO papers(id,title) VALUES('a',?),('b','=A2')", (self.title,))
            c.execute("INSERT INTO bookmarks VALUES('a')")
            c.execute("INSERT INTO seeds(paper_id) VALUES('b')")

    def download(self, name):
        response = self.client.post("/api/export-csv", data={"file": name},
                                    headers={"Origin": "http://localhost"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Content-Disposition"], f'attachment; filename="{name}"')
        self.assertTrue(response.cache_control.no_store)
        self.assertEqual(response.mimetype, "text/csv")
        self.assertTrue(response.data.startswith(b"\xef\xbb\xbf"))
        return list(csv.DictReader(io.StringIO(response.data.decode("utf-8-sig"), newline="")))

    def test_only_local_forms_can_select_a_known_list(self):
        url = "/api/export-csv"
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn('method="post" action="/api/export-csv"', html)
        self.assertIn('value="feedback.csv"', html)
        for kwargs in ({"base_url": "https://example.org"}, {"headers": {"Origin": "http://localhost:5008"}},
                       {"headers": {"X-Forwarded-Host": "localhost"}}, {"headers": {"Forwarded": "for=127.0.0.1"}},
                       {"environ_overrides": {"REMOTE_ADDR": "192.0.2.1"}}):
            with self.subTest(kwargs=kwargs):
                response = self.client.post(url, data={"file": "feedback.csv"}, **kwargs)
                self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.get(url).status_code, 405)
        for name in ("", "config.json", "../feedback.csv", "profile.json", "papers.db"):
            self.assertEqual(self.client.post(url, data={"file": name}).status_code, 400)

    def test_vote_undo_and_download_do_not_create_or_edit_csvs(self):
        self.assertEqual(self.download("feedback.csv"), [])
        self.assertEqual(list(self.data.glob("*.csv")), [])
        old = self.data / "feedback.csv"
        old.write_bytes(b"label,id,title\n-1,a,stale\n")
        change = self.client.post("/api/vote", json={"id": "a", "label": 1}).get_json()
        self.assertTrue(change["undo"])
        old.write_bytes(b"label,id,title\n-1,a,edited\n")
        votes = self.download("feedback.csv")
        self.assertEqual([(r["id"], r["label"], r["title"]) for r in votes], [("a", "1", self.title)])
        self.assertEqual(self.client.post("/api/vote/undo", json={"token": change["undo"]}).status_code, 200)
        self.assertEqual(self.download("feedback.csv"), [])
        self.assertEqual(self.download("bookmarks.csv")[0]["title"], self.title)
        self.assertEqual(old.read_bytes(), b"label,id,title\n-1,a,edited\n")
        self.assertEqual(list(self.data.glob("*.csv")), [old])
        self.assertFalse(list(self.data.glob("*.pending")))
        self.assertFalse((self.data / "backups").exists())

    def test_old_files_are_ignored_and_manual_export_reads_sqlite(self):
        old = self.data / "seeds.csv"
        old.write_text("id,title\n2601.01234,Old\n")
        journallist.write([dict(name="Science", id="S100", days=5)])
        with db.db() as c:
            c.execute("INSERT INTO votes(paper_id,label) VALUES('doi:10.1/other',-1)")
        with patch.object(app, "start_job") as job:
            response = self.client.get("/api/papers?view=seeds&sort=date")
            self.assertEqual([p["id"] for p in response.get_json()["papers"]], ["b"])
            job.assert_not_called()
        self.assertEqual(self.download("seeds.csv"), [{"id": "b", "title": "'=A2"}])
        self.assertEqual(self.download("journals.csv")[0]["name"], "Science")
        self.assertEqual(self.download("feedback.csv"), [{"id": "doi:10.1/other", "label": "-1", "title": ""}])
        folder = self.root / "databackup"
        csv_export.export(folder)
        self.assertEqual({p.name for p in folder.iterdir()}, set(csv_export.FILES))
        self.assertIn("doi:10.1/other", (folder / "feedback.csv").read_text(encoding="utf-8-sig"))
        self.assertNotIn("2601.01234", (folder / "seeds.csv").read_text(encoding="utf-8-sig"))
        self.assertIn("2601.01234", old.read_text())
