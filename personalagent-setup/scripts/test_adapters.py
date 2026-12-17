#!/usr/bin/env python3
"""Offline tests for adapter templates + Windows .bat wake support."""
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent


def load(name, rel):
    spec = importlib.util.spec_from_file_location(name, HERE / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


gh = load("adapter_github", "adapters/github_issues.py")
rss = load("adapter_rss", "adapters/rss_feed.py")
api = load("adapter_json_api", "adapters/json_api.py")
sentinel = load("sentinel_mod", "sentinel.py")


class GitHubAdapter(unittest.TestCase):
    ISSUE = {"number": 7, "title": "卡住了", "state": "open",
             "labels": [{"name": "blocked"}],
             "assignee": {"login": "editor"},
             "html_url": "https://github.com/o/r/issues/7",
             "updated_at": "2026-12-17T10:00:00Z"}

    def test_blocked_and_mentions(self):
        (e,) = gh.to_events([self.ISSUE], "o/r", me="editor")
        self.assertEqual(e["status"], "blocked")
        self.assertTrue(e["mentions_me"])
        self.assertEqual(e["target"], "editor")

    def test_same_number_new_update_new_id(self):
        a = gh.to_events([self.ISSUE], "o/r")[0]["id"]
        changed = dict(self.ISSUE, updated_at="2026-12-17T11:00:00Z")
        b = gh.to_events([changed], "o/r")[0]["id"]
        self.assertNotEqual(a, b)  # open -> blocked must re-trigger

    def test_prs_excluded_and_atomic_write(self):
        pr = dict(self.ISSUE, number=8, pull_request={"url": "x"})
        events = gh.to_events([self.ISSUE, pr], "o/r")
        self.assertEqual(len(events), 1)
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "sub" / "issues.jsonl"
            gh.write_jsonl(events, out)
            rows = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(rows[0]["task_id"], "o/r#7")
            self.assertEqual(list(out.parent.glob("*.tmp")), [])


class RssAdapter(unittest.TestCase):
    FEED = (b'<?xml version="1.0"?><rss version="2.0"><channel>'
            b"<item><guid>g1</guid><title>Hello</title>"
            b"<link>https://example.com/1</link>"
            b"<description>body</description><pubDate>Mon</pubDate></item>"
            b"</channel></rss>")

    def test_parse_and_versioned_id(self):
        (e,) = rss.parse_feed(self.FEED)
        self.assertEqual(e["title"], "Hello")
        edited = self.FEED.replace(b"Hello", b"Hello v2")
        (e2,) = rss.parse_feed(edited)
        self.assertNotEqual(e["id"], e2["id"])  # same guid, edited -> new event

    def test_dtd_rejected(self):
        with self.assertRaises(ValueError):
            rss.parse_feed(b"<!DOCTYPE rss [<!ENTITY x 'y'>]><rss/>")


class JsonApiAdapter(unittest.TestCase):
    def _args(self, **kw):
        import argparse
        base = dict(items_path="data.items", id_field="id", title_field="title",
                    status_field="status", target_field="assignee",
                    link_field="", version_field="updated_at")
        base.update(kw)
        return argparse.Namespace(**base)

    def test_version_field_in_id(self):
        payload = {"data": {"items": [
            {"id": 3, "title": "t", "status": "open", "assignee": "editor",
             "updated_at": "2026-12-17T10:00:00Z"}]}}
        (e,) = api.to_events(payload, self._args())
        self.assertEqual(e["id"], "3:2026-12-17T10:00:00Z")
        payload["data"]["items"][0].update(
            status="blocked", updated_at="2026-12-17T12:00:00Z")
        (e2,) = api.to_events(payload, self._args())
        self.assertNotEqual(e["id"], e2["id"])
        self.assertEqual(e2["status"], "blocked")

    def test_missing_token_env_fails_loud(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.dict(os.environ, {}, clear=True):
                with self.assertRaises(SystemExit):
                    api.main(["--url", "https://api.example.com/x",
                              "--token-env", "NOPE_TOKEN",
                              "--out", str(Path(d) / "o.jsonl")])


class WakeBat(unittest.TestCase):
    def test_bat_wrapped_with_cmd_exe(self):
        cmd = json.dumps([r"C:\Tools\receiver.bat", "arg1"])
        with mock.patch.dict(os.environ, {"COMSPEC": r"C:\Windows\System32\cmd.exe"}), \
                mock.patch.object(sentinel.subprocess, "run") as run:
            deliver = sentinel.wake_command(cmd)
            deliver("evt-1", {"id": "x", "title": "t"})
        argv = run.call_args[0][0]
        self.assertEqual(argv, [r"C:\Windows\System32\cmd.exe", "/d", "/c",
                                r"C:\Tools\receiver.bat", "arg1"])
        self.assertFalse(run.call_args[1]["shell"])
        self.assertIn(b"evt-1", run.call_args[1]["input"])

    def test_relative_path_still_rejected(self):
        with self.assertRaises(ValueError):
            sentinel.wake_command(json.dumps(["receiver.bat"]))


if __name__ == "__main__":
    unittest.main()
