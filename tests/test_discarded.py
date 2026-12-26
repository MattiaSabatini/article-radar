"""Vote lists should load only one page of details, even for searches and re-ranked results."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app
import db
import feedback
import rank


class DiscardedTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.scores = {str(i): float(i) / 5 for i in range(405)}
        for stub in (
            patch.object(db, "DB_PATH", Path(tmp.name) / "papers.db"),
            patch.object(app, "load_config", return_value=dict(app.DEFAULT_CONFIG)),
            patch.object(feedback, "_last_vote", None),
            patch.object(rank, "score_all", return_value=(self.scores, "classifier")),
        ):
            stub.start()
            self.addCleanup(stub.stop)
        db.init()
        with db.db() as c:
            c.executemany(
                "INSERT INTO papers(id,title,abstract,authors,journal,published) VALUES(?,?,?,?,?,?)",
                [(str(i), f"Paper {i}", "Rare term" if i == 401 else "Text",
                  "Author Z" if i == 403 else "Author A", "Test Journal" if i % 2 else None,
                  "2026-01-01") for i in range(406)])
            # Identical vote times exercise the tie-break across pages.
            c.executemany("INSERT INTO votes(paper_id,label,ts) VALUES(?,?,'2026-01-01')",
                          [(str(i), -1 if i < 405 else 1) for i in range(406)])
        self.client = app.app.test_client()

    def page(self, *, view="disliked", shown=None, **args):
        params = dict(view=view, **args)
        if shown is None:
            res = self.client.get("/api/papers", query_string=params)
        else:
            res = self.client.post("/api/papers", query_string=params, json={"shown": shown})
        self.assertEqual(res.status_code, 200)
        return res.get_json()

    @staticmethod
    def ids(page):
        return [p["id"] for p in page["papers"]]

    def test_all_orders_and_boundaries(self):
        for sort in ("published", "published_asc", "score", "score_asc"):
            with self.subTest(sort=sort), patch.object(app, "pack", wraps=app.pack) as pack:
                pages = [self.page(sort=sort, offset=i) for i in (0, 200, 400, 600)]
                self.assertEqual([len(call.args[0]) for call in pack.call_args_list], [200, 200, 5, 0])
                self.assertEqual([p["has_more"] for p in pages], [True, True, False, False])
                self.assertTrue(all(p["total"] == 405 for p in pages))
                expected = list(map(str, range(405)))
                # All publication dates are equal, so both directions keep the same tie order.
                if sort == "score":
                    expected.reverse()
                self.assertEqual([pid for p in pages for pid in self.ids(p)], expected)
        for invalid in ("-10", "bad"):
            self.assertEqual(self.ids(self.page(offset=invalid)), self.ids(self.page()))

    def test_global_search_and_source_filters(self):
        self.assertEqual(self.ids(self.page(q="Rare term", sort="date")), ["401"])
        self.assertEqual(self.ids(self.page(q="Author Z", journal="Test Journal")), ["403"])
        self.assertEqual(self.ids(self.page(q="Paper 404", journal="__arxiv__")), ["404"])
        self.assertEqual(self.page(q="Rare term", journal="__arxiv__")["total"], 0)
        first = self.page(journal="Test Journal")
        self.assertEqual(first["total"], 202)
        last = self.page(journal="Test Journal", shown=self.ids(first))
        self.assertEqual(self.ids(last), ["3", "1"])
        self.assertFalse(last["has_more"])

    def test_liked_pages_and_search_include_all_matches_without_embeddings(self):
        with db.db() as c:
            c.execute("UPDATE votes SET label=-label")
        for sort in ("published", "published_asc", "score", "score_asc"):
            args = dict(view="liked", sort=sort)
            with self.subTest(sort=sort), patch.object(app, "pack", wraps=app.pack) as pack:
                first = self.page(**args)
                self.assertEqual(first["total"], 405)
                self.assertTrue(first["snapshot"])
                second = self.page(**args, snapshot=first["snapshot"], offset=first["next_offset"])
                last = self.page(**args, snapshot=second["snapshot"], offset=second["next_offset"])
                self.assertEqual([len(call.args[0]) for call in pack.call_args_list], [200, 200, 5])
                self.assertEqual([p["has_more"] for p in (first, second, last)], [True, True, False])
                expected = list(map(str, range(405)))
                if sort == "score":
                    expected.reverse()
                self.assertEqual(self.ids(first) + self.ids(second) + self.ids(last), expected)
        filtered = self.page(view="liked", journal="Test Journal", sort="published")
        self.assertEqual(filtered["total"], 202)
        self.assertNotIn("401", self.ids(filtered))
        found = self.page(view="liked", q="Rare term", journal="Test Journal")
        self.assertEqual(self.ids(found), ["401"])
        self.assertIsNone(found["snapshot"])
        self.assertEqual(self.ids(self.page(view="liked", q="Author Z")), ["403"])
        self.assertEqual(self.ids(self.page(view="liked", q="Paper 405")), [])

    def test_search_matches_literal_phrases_in_all_three_fields(self):
        with db.db() as c:
            c.execute("UPDATE papers SET title='95% confidence' WHERE id='1'")
            c.execute("UPDATE papers SET title='950 confidence' WHERE id='2'")
            c.execute("UPDATE papers SET abstract='Measuring x_i' WHERE id='3'")
            c.execute("UPDATE papers SET abstract='Measuring x0i' WHERE id='4'")
            c.execute("UPDATE papers SET authors='Group!_A' WHERE id='5'")
        self.assertEqual(self.ids(self.page(q=" 95% CONFIDENCE ")), ["1"])
        self.assertEqual(self.ids(self.page(q="X_i")), ["3"])
        self.assertEqual(self.ids(self.page(q="!_")), ["5"])
        self.assertEqual(self.ids(self.page(q="group!_a", journal="Test Journal")), ["5"])

    def test_changed_vote_and_new_scores_do_not_repeat_or_skip_results(self):
        visible = self.ids(self.page())
        changed = visible.pop(0)
        result = self.client.post("/api/vote", json={"id": changed, "label": 1})
        self.assertEqual(result.status_code, 200)
        for pid in self.scores:
            self.scores[pid] = 100 - self.scores[pid]
        second = self.page(offset=len(visible), shown=visible)
        self.assertEqual(second["total"], 404)
        self.assertEqual(self.ids(second), list(map(str, range(200))))
        visible.extend(self.ids(second))
        third = self.page(shown=visible)
        self.assertFalse(third["has_more"])
        visible.extend(self.ids(third))
        self.assertEqual(sorted(map(int, visible)), list(range(404)))

    def test_other_tabs_keep_their_original_fields(self):
        liked = self.client.get("/api/papers?view=liked").get_json()
        self.assertEqual(self.ids(liked), ["405"])
        archive = self.client.get("/api/papers?view=archive&q=Paper%20405").get_json()
        self.assertEqual(archive["papers"][0]["vote"], 1)
        self.assertFalse(archive["papers"][0]["seed"])
