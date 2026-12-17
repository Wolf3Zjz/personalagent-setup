import json
import os
from contextlib import closing
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import sentinel as s


class SentinelTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / "db.sqlite"
        self.c = s.db(self.path)
        self.addCleanup(self.c.close)
        self.c.executescript(s.DDL)
        self.args = dict(source="fixture", fmt="jsonl", stream="a")

    def run_rows(self, now, rows, **kwargs):
        return s.poll(self.c, **self.args, now=now, fetch=lambda *_: rows, **kwargs)

    def test_baseline_unordered_and_duplicate(self):
        self.assertEqual(
            self.run_rows(10, [{"id": 99, "mentions_me": True}])["queued"], 0
        )
        rows = [{"id": 105, "mentions_me": True}, {"id": 101, "status": "blocked"}]
        self.assertEqual(self.run_rows(11, rows)["queued"], 2)
        self.assertEqual(self.run_rows(12, list(reversed(rows)))["queued"], 0)
        self.assertEqual(s.inspect(self.path, 20, now=12)["inbox"], {"local": 2})

    def test_backoff_watch_and_recovery(self):
        def bad(*_):
            raise OSError("secret marker will not leak")

        result = lambda now: s.poll(self.c, **self.args, now=now, fetch=bad)
        self.assertEqual(result(10)["failure_count"], 1)
        self.assertEqual(result(20)["state"], "backoff")
        self.assertEqual(result(40)["failure_count"], 2)
        self.assertEqual(result(100)["failure_count"], 3)
        status = s.inspect(self.path, 60, now=101)
        self.assertTrue(status["stale"])
        self.assertEqual(status["active_alerts"], ["source"])
        self.assertEqual(
            self.c.execute("SELECT detail FROM alerts").fetchone()[0], "OSError"
        )
        self.run_rows(220, [])
        self.assertEqual(s.inspect(self.path, 60, now=222)["active_alerts"], [])

    def test_pending_retry_stable_id(self):
        self.run_rows(
            1,
            [{"id": "e", "mentions_me": True, "title": "stub", "password": "ignore"}],
            include_existing=True,
            remote=True,
        )
        calls = []

        def lose(eid, payload):
            calls.append(eid)
            self.assertNotIn("password", payload)
            raise TimeoutError()

        self.assertEqual(s.drain(self.c, lose, now=2), {"acked": 0, "failed": 1})
        self.assertEqual(s.drain(self.c, lose, now=20), {"acked": 0, "failed": 0})
        self.assertEqual(
            s.drain(self.c, lambda eid, _: calls.append(eid), now=32),
            {"acked": 1, "failed": 0},
        )
        self.assertEqual(calls[0], calls[1])
        self.assertEqual(s.inspect(self.path, 90, now=32)["inbox"], {"acked": 1})

    def test_rss_json_and_bad_input(self):
        p = self.root / "sample"
        p.write_text(
            '<rss version="2.0"><channel><item><guid>123</guid><title>Update</title></item></channel></rss>',
            encoding="utf-8",
        )
        self.assertEqual(list(s.read_source(str(p), "rss"))[0]["id"], "123")
        p.write_text('{"items":[{"id":1}]}', encoding="utf-8")
        self.assertEqual(list(s.read_source(str(p), "json")), [{"id": 1}])
        p.write_text('{"id":1}\n{"id":1,"title":"different"}', encoding="utf-8")
        self.assertRaises(ValueError, s.read_source, str(p), "jsonl")
        p.write_text("<!DOCTYPE x><rss></rss>", encoding="utf-8")
        self.assertRaises(ValueError, s.read_source, str(p), "rss")

    def test_source_binding_prevents_switching(self):
        self.run_rows(1, [])
        with self.assertRaises(ValueError):
            s.poll(
                self.c,
                source="other",
                fmt="jsonl",
                stream="a",
                now=2,
                fetch=lambda *_: [],
            )

    def test_single_writer(self):
        self.c.execute("BEGIN IMMEDIATE")
        with closing(s.db(self.path)) as another:
            with self.assertRaises(s.sqlite3.OperationalError):
                another.execute("BEGIN IMMEDIATE")
        self.c.rollback()

    def test_cli_demo_isolated_and_repeatable(self):
        cmd = [sys.executable, str(Path(s.__file__).resolve()), "--demo"]
        old = self.path.read_bytes()
        for _ in range(2):
            result = subprocess.run(
                cmd,
                cwd=self.root,
                capture_output=True,
                check=True,
                text=True,
                env=dict(os.environ, PYTHONIOENCODING="utf-8"),
            )
            self.assertEqual(json.loads(result.stdout)["demo"], "PASS")
        self.assertEqual(self.path.read_bytes(), old)
        self.assertEqual(sorted(x.name for x in self.root.iterdir()), ["db.sqlite"])


# --- v1.3 additions ---
import aggregate as agg
import sentinel


class V13(unittest.TestCase):
    def test_csv_atom_autoid_nested(self):
        import tempfile, pathlib

        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            (d / "a.csv").write_text("id,title\n1,价格变了\n", encoding="utf-8")
            self.assertEqual(
                list(sentinel.read_source(str(d / "a.csv"), "csv"))[0]["title"],
                "价格变了",
            )
            (d / "a.json").write_text(
                '{"data":{"items":[{"name":"无id条目"}]}}', encoding="utf-8"
            )
            rows = list(
                sentinel.read_source(
                    str(d / "a.json"),
                    "json",
                    title_field="name",
                    items_path="data.items",
                )
            )
            self.assertTrue(rows[0]["id"].startswith("auto-"))
            self.assertEqual(rows[0]["title"], "无id条目")
            (d / "a.atom").write_text(
                '<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>e1</id><title>Atom条目</title><link href="https://example.com/1"/></entry></feed>',
                encoding="utf-8",
            )
            self.assertEqual(
                list(sentinel.read_source(str(d / "a.atom"), "atom"))[0]["id"], "e1"
            )

    def test_stats_and_alert_file(self):
        import tempfile, pathlib
        from contextlib import closing

        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            feed = d / "f.jsonl"
            dbp = d / "s.sqlite"
            alertf = d / "alerts.log"
            feed.write_text(
                '{"id":1,"title":"旧","mentions_me":true}\n', encoding="utf-8"
            )
            with closing(sentinel.db(dbp)) as c:
                c.executescript(sentinel.DDL)
                sentinel.poll(c, source=str(feed), fmt="jsonl", stream="t", now=100)
                with feed.open("a", encoding="utf-8") as f:
                    f.write('{"id":2,"title":"新","mentions_me":true}\n')
                sentinel.poll(c, source=str(feed), fmt="jsonl", stream="t", now=101)
                feed.unlink()
                for t in (120, 150, 210):
                    sentinel.poll(c, source=str(feed), fmt="jsonl", stream="t", now=t)
                sent = sentinel.notify_alerts(c, {"file": str(alertf)}, now=211)
                sent2 = sentinel.notify_alerts(c, {"file": str(alertf)}, now=212)
            st = sentinel.stats(dbp)
            self.assertEqual(st["queued_events"], 1)
            self.assertGreaterEqual(st["polls"], 5)
            self.assertEqual(sent, ["source"])
            self.assertEqual(sent2, [])
            self.assertIn("告警", alertf.read_text(encoding="utf-8"))

    def test_aggregate_dedup_sort(self):
        import tempfile, pathlib

        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            (d / "w.jsonl").write_text(
                '{"source":"天气","title":"带伞","body":"有雨","priority":2}\n{"source":"天气","title":"带伞","body":"有雨","priority":2}\n',
                encoding="utf-8",
            )
            (d / "n.jsonl").write_text(
                '{"source":"资讯","title":"头条","body":"...","priority":1}\n',
                encoding="utf-8",
            )
            items = agg.load([str(d / "w.jsonl"), str(d / "n.jsonl")])
            self.assertEqual(len(items), 2)
            self.assertEqual(items[0]["source"], "资讯")
            self.assertIn("带伞", agg.render(items))


if __name__ == "__main__":
    unittest.main()
