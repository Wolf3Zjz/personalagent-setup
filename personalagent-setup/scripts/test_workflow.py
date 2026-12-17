"""Regression coverage for CLI contracts and the public offline workflow."""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request

import aggregate as a
import sentinel as s
import workflow as w


class Offline(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.feed = self.base / "feed.jsonl"
        self.feed.write_text("", encoding="utf-8")
        self.db = self.base / "private.sqlite"
        self.log = self.base / "alerts.log"
        self.alert = ["--alert-file", str(self.log)]
        self.env = patch.dict(os.environ, {}, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)
        for key in list(os.environ):
            if key.startswith(("PAGENT_", "PA_TEST_")):
                os.environ.pop(key)
        self.net = patch(
            "urllib.request.OpenerDirector.open",
            side_effect=AssertionError("network disabled"),
        )
        self.net.start()
        self.addCleanup(self.net.stop)

    def call(self, func, *args):
        stream = io.StringIO()
        with redirect_stdout(stream):
            rc = func(list(args))
        return rc, json.loads(stream.getvalue())

    def cli(self, now, *args):
        with patch("sentinel.time.time", return_value=now):
            return self.call(s.main, "--db", str(self.db), *args)

    def poll(self, now, *args):
        return self.cli(now, "--source", str(self.feed), *args)

    def watch(self, now, *args):
        return self.cli(now, "--watch", "--stale-seconds", "10", *args)

    def test_expiry_recovery_recurrence(self):
        self.poll(100)
        rc, r = self.watch(111, *self.alert)
        self.assertEqual(
            (rc, r["active_alerts"], r["alerts_sent"]), (2, ["stale"], ["stale"])
        )
        self.assertEqual(self.watch(112, *self.alert)[1]["alerts_sent"], [])
        self.poll(115)
        rc, r = self.watch(116, *self.alert)
        self.assertEqual((rc, r["stale"], r["active_alerts"]), (0, False, []))
        self.assertEqual(self.watch(126, *self.alert)[1]["alerts_sent"], ["stale"])
        self.assertEqual(len(self.log.read_text(encoding="utf8").splitlines()), 2)

    def test_missing_config_preserves_watch(self):
        self.poll(1)
        for offset, opts in enumerate(
            (["--alert-email"], ["--alert-webhook-env", "PA_TEST_MISSING"])
        ):
            start = 100 * offset
            self.poll(start + 1)
            rc, report = self.watch(start + 2, *opts)
            self.assertEqual(rc, 2)
            self.assertFalse(report["stale"])
            self.assertTrue(report["alert_errors"])
            rc, report = self.watch(start + 20, *opts, *self.alert)
            self.assertTrue(report["stale"])
            self.assertEqual(report["active_alerts"], ["stale"])
            self.assertTrue(report["alert_errors"])
            self.assertEqual(self.poll(start + 30, *opts)[0], 2)

    def test_failure_and_backoff_nonzero(self):
        self.poll(0)
        self.feed.unlink()
        self.assertEqual(self.poll(1)[0], 1)
        rc, r = self.poll(2)
        self.assertEqual((rc, r["state"]), (1, "backoff"))
        self.poll(31)
        self.assertEqual(self.poll(91, *self.alert)[1]["active_alerts"], ["source"])
        self.feed.write_bytes(b"")
        self.assertEqual(self.poll(211)[0], 0)
        self.assertEqual(self.watch(212)[0], 0)
        self.feed.unlink()
        for t in (220, 250, 310):
            self.poll(t, *self.alert)
        self.assertEqual(len(self.log.read_text(encoding="utf8").splitlines()), 2)
        self.assertEqual(s.stats(self.db)["backoff_rounds"], 1)

    def test_auth_failure_immediate(self):
        with patch(
            "sentinel.read_source",
            side_effect=HTTPError("private", 401, "secret", {}, None),
        ):
            rc, r = self.poll(11, *self.alert)
        self.assertEqual((rc, r["active_alerts"]), (1, ["source"]))
        self.assertNotIn("secret", self.log.read_text(encoding="utf8"))

    def test_channel_failure_retried_independently(self):
        self.poll(1)
        os.environ["PA_TEST_URL"] = "https://example.invalid/private"
        opts = self.alert + ["--alert-webhook-env", "PA_TEST_URL"]
        with patch(
            "sentinel.request", side_effect=[TimeoutError("private"), b""]
        ) as send:
            r = self.watch(12, *opts)[1]
            self.assertEqual(r["alert_errors"], ["webhook:TimeoutError"])
            self.assertEqual(self.watch(13, *opts)[1]["alert_errors"], [])
            self.watch(14, *opts)
            self.assertEqual(send.call_count, 2)
        self.assertEqual(len(self.log.read_bytes().splitlines()), 1)

    def test_email_starttls_simulated(self):
        self.poll(1)
        os.environ.update(
            PAGENT_SMTP_HOST="example.invalid",
            PAGENT_SMTP_FROM="a@example.invalid",
            PAGENT_SMTP_TO="b@example.invalid",
        )
        with patch("sentinel.smtplib.SMTP") as smtp:
            client = smtp.return_value.__enter__.return_value
            client.send_message.return_value = {}
            self.assertEqual(
                self.watch(12, "--alert-email")[1]["alerts_sent"], ["stale"]
            )
            client.starttls.assert_called_once()
            client.send_message.assert_called_once()

    def test_missing_database_alerts_without_creation(self):
        rc, r = self.watch(20, *self.alert)
        self.assertEqual((rc, r["state"]), (2, "monitor_unavailable"))
        self.assertFalse(self.db.exists())
        self.assertTrue(self.log.exists())

    def test_delivery_retry_code_and_receiver_confirmation(self):
        os.environ.update(
            PA_TEST_URL="https://example.invalid/in", PAGENT_WEBHOOK_TOKEN="fake"
        )
        args = ["--webhook-env", "PA_TEST_URL", "--include-existing"]
        self.feed.write_bytes(b'{"id":1,"status":"blocked"}')
        with patch(
            "sentinel.request",
            side_effect=[TimeoutError(), TimeoutError(), TimeoutError(), b""],
        ) as send:
            for t in (1, 2, 31, 91):
                self.assertEqual(self.poll(t, *args)[0], 1)
            self.assertIn("delivery", self.watch(92)[1]["active_alerts"])
            self.assertEqual(self.poll(211, *args)[0], 0)
            self.assertEqual(
                len({call.args[2]["Idempotency-Key"] for call in send.call_args_list}),
                1,
            )
        self.assertEqual(s.stats(self.db)["inbox"], {"acked": 1})
        self.assertEqual(s.stats(self.db)["delivery_attempts"], 4)

    def test_argv_receives_json_and_no_private_body(self):
        dest = self.base / "event.json"
        receiver = self.base / "receive.py"
        receiver.write_text(
            "from pathlib import Path\nimport sys\nPath(sys.argv[1]).write_bytes(sys.stdin.buffer.read())",
            encoding="utf-8",
        )
        os.environ["PA_TEST_CMD"] = json.dumps(
            [sys.executable, str(receiver), str(dest)]
        )
        cmd = ["--wake-cmd-env", "PA_TEST_CMD"]
        self.poll(1, *cmd)
        self.assertFalse(dest.exists())
        self.feed.write_bytes(
            b'{"id":9,"title":"$(untrusted)","status":"blocked","body":"private","public_context":"test"}'
        )
        self.assertEqual(self.poll(2, *cmd)[1]["acked"], 1)
        self.assertEqual(
            json.loads(dest.read_bytes())["data"], {"id": 9, "title": "$(untrusted)"}
        )
        self.assertEqual(self.poll(3)[0], 2)

    def test_context_explicit_and_bounded(self):
        row = {
            "id": "evt",
            "body": "private",
            "public_context": "x" * 501,
            "link": "https://example.invalid/a?secret=1",
        }
        self.assertEqual(s.clean(row), {"id": "evt", "title": ""})
        self.assertEqual(s.clean(row, True)["context"], "x" * 500)

    def test_empty_json_list_and_csv_flags(self):
        self.feed.write_bytes(b'{"items":[]}')
        self.assertEqual(list(s.read_source(str(self.feed), "json")), [])
        self.feed.write_bytes(b"id,mentions_me\n1,true\n2,False\n")
        self.assertEqual(
            [s.match(r, None) for r in s.read_source(str(self.feed), "csv")],
            [True, False],
        )

    def test_rule_and_target_are_conjunctive(self):
        row = {
            "status": "blocked",
            "target": "other",
            "mentions_me": True,
            "title": "patch",
        }
        self.assertFalse(s.match(row, "patch", "default", "editor"))
        self.assertFalse(s.match(row, "other", "keyword", "other"))
        self.assertTrue(s.match(row, "PATCH", "keyword", "other"))

    def test_offline_workflow_contract(self):
        home = self.base / "agent"

        def call(action, *params):
            return self.call(w.main, action, "--home", str(home), *params)

        init = ["init", "--plan", str(w.ROOT / "assets/plan.example.json")]
        self.assertEqual(call(*init)[0], 0)
        self.assertEqual(call(*init)[0], 2)
        self.assertTrue(call("show")[1]["schedule_is_proposal"])
        self.assertEqual(call("poll")[1]["queued"], 0)
        with (home / "demo.jsonl").open("ab") as f:
            f.write((w.ROOT / "assets/新增事件.jsonl").read_bytes())
        self.assertEqual(call("poll")[1]["queued"], 1)
        self.assertEqual(call("poll")[1]["queued"], 0)
        self.assertEqual(call("inbox")[1][0]["payload"]["id"], "demo:004:1")
        self.assertEqual(call("watch")[0], 0)
        stats = call("stats")[1]
        self.assertNotIn("model_wakes", stats)
        self.assertEqual((stats["polls"], stats["queued_events"]), (3, 1))

    def test_bad_line_never_sends_partial(self):
        self.feed.write_bytes(b'{"source":"a","title":"b","body":"c"}\n{bad-secret')
        dest = self.base / "out.md"
        with patch("aggregate.request") as send:
            rc, r = self.call(a.main, "--source", str(self.feed), "--out", str(dest))
            self.assertEqual(rc, 1)
            self.assertIn("line 2", r["error"])
            self.assertNotIn("secret", r["error"])
            self.assertFalse(dest.exists())
            send.assert_not_called()

    def test_no_blank_headers(self):
        self.feed.write_bytes(b'{"title":"x","body":"b"}')
        self.assertRaises(a.InputError, a.load, [self.feed])
        self.assertNotIn("[]", a.render(a.load([w.ROOT / "assets/示例台账.jsonl"])))

    def test_conflicting_id_fails_closed(self):
        self.feed.write_bytes(
            b'{"id":"x","source":"a","title":"b","body":"c"}\n{"id":"x","source":"a","title":"b","body":"d"}'
        )
        self.assertRaises(a.InputError, a.load, [self.feed])

    def test_stale_and_future(self):
        self.feed.write_bytes(
            b'{"source":"a","title":"b","body":"c","ts":"2026-01-01T12:00:00Z"}'
        )
        for hour in [11, 13]:
            self.assertRaises(
                a.InputError,
                a.load,
                [self.feed],
                60,
                datetime(2026, 1, 1, hour, tzinfo=timezone.utc),
            )

    def test_approved_digest_rechecked(self):
        row = {
            "source": "a",
            "title": "b",
            "body": "c",
            "ts": datetime.now(timezone.utc).isoformat(),
        }
        self.feed.write_text(json.dumps(row), encoding="utf8")
        os.environ.update(
            PA_TEST_URL="https://example.invalid", PAGENT_OUTLET_TOKEN="fake"
        )
        args = ["--source", str(self.feed), "--max-age-seconds", "600"]
        digest = self.call(a.main, *args)[1]["sha256"]
        args += ["--webhook-env", "PA_TEST_URL", "--confirm-sha256", digest]
        with patch("aggregate.request") as send:
            self.assertTrue(self.call(a.main, *args)[1]["accepted"])
            self.feed.write_text(
                json.dumps(dict(row, title="changed")), encoding="utf8"
            )
            self.assertEqual(self.call(a.main, *args)[0], 1)
            send.assert_called_once()

    def test_redirect_refused_and_empty_silent(self):
        self.assertIsNone(
            s.NoRedirect().redirect_request(
                Request("https://example.invalid"),
                None,
                302,
                "",
                {},
                "https://other.invalid",
            )
        )
        with patch("aggregate.request") as send:
            self.assertEqual(
                self.call(a.main, "--source", str(self.feed))[1]["state"], "empty"
            )
            send.assert_not_called()

    def test_watch_survives_broken_plan(self):
        home = self.base / "agent"
        self.call(
            w.main,
            "init",
            "--home",
            str(home),
            "--plan",
            str(w.ROOT / "assets/plan.example.json"),
        )
        with patch("sentinel.time.time", return_value=1):
            self.assertEqual(self.call(w.main, "poll", "--home", str(home))[0], 0)
        (home / "plan.json").write_bytes(b"{bad")
        self.assertEqual(self.call(w.main, "poll", "--home", str(home))[0], 2)
        with patch("sentinel.time.time", return_value=902):
            rc, report = self.call(w.main, "watch", "--home", str(home))
        self.assertEqual((rc, report["active_alerts"]), (2, ["stale"]))

    def test_invalid_endpoint_is_visible(self):
        self.poll(1)
        for url in (
            "http://example.invalid",
            "https://example.invalid:bad",
            "https://name:pass@example.invalid",
        ):
            os.environ["PA_TEST_URL"] = url
            rc, report = self.watch(2, "--alert-webhook-env", "PA_TEST_URL")
            self.assertEqual((rc, report["stale"]), (2, False))
            self.assertTrue(report["alert_errors"])

    def test_cli_errors_return_json(self):
        import subprocess

        env = dict(os.environ, PYTHONUTF8="1")
        for args, expected in [
            (["--source", str(self.base / "missing")], 1),
            (["--source", str(self.base / "missing")], 1),
            (["--watch", "--alert-email"], 2),
        ]:
            proc = subprocess.run(
                [sys.executable, s.__file__, "--db", str(self.db)] + args,
                env=env,
                capture_output=True,
                check=False,
            )
            self.assertEqual(proc.returncode, expected)
            self.assertEqual(proc.stderr, b"")
            result = json.loads(proc.stdout)
            self.assertTrue("state" in result or result["stale"])

    def test_invalid_plan_cannot_create_workspace(self):
        home = self.base / "agent"
        plan = self.base / "invalid.json"
        data = json.loads(
            (w.ROOT / "assets/plan.example.json").read_text(encoding="utf-8")
        )
        for update in (
            {"rule": "other"},
            {"source": "http://example.invalid"},
            {"interval_seconds": 1},
            {"rule": "keyword", "keyword": ""},
            {"daily_time": "25:60"},
        ):
            plan.write_text(json.dumps(dict(data, **update)), encoding="utf-8")
            self.assertEqual(
                self.call(w.main, "init", "--home", str(home), "--plan", str(plan))[0],
                2,
            )
            self.assertFalse(home.exists())


if __name__ == "__main__":
    unittest.main()
