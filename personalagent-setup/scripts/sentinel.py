#!/usr/bin/env python3
"""PersonalAgent Sentinel 2.1. Stdlib only; no LLM calls (zero model quota). Run --help."""

import argparse
import ssl
import csv
import io
import smtplib
import subprocess
from email.message import EmailMessage
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree import ElementTree

LIMIT = 2 * 1024 * 1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def https(value):
    u = urlsplit(value)
    if (
        u.scheme != "https"
        or not u.hostname
        or u.username is not None
        or u.password is not None
        or u.fragment
        or u.port == 0
        or "\\" in value
        or any(ch.isspace() or ord(ch) < 32 for ch in value)
    ):
        raise ValueError("Use HTTPS without embedded credentials or a fragment")
    return value


def request(url, body=None, headers=None):
    with build_opener(NoRedirect()).open(
        Request(https(url), data=body, headers=headers or {}), timeout=10
    ) as reply:
        if not 200 <= reply.status < 300:
            raise OSError("HTTP delivery failed")
        data = reply.read(LIMIT + 1) if body is None else b""
    if len(data) > LIMIT:
        raise ValueError("Source exceeds size limit")
    return data


def _auto_id(row):
    basis = json.dumps(row, ensure_ascii=False, sort_keys=True)
    return "auto-" + hashlib.sha256(basis.encode()).hexdigest()[:24]


def read_source(source, fmt, id_field="id", title_field="title", items_path=None):
    if source.startswith("https://"):
        raw = request(source)
    else:
        with Path(source).open("rb") as f:
            raw = f.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError("Source exceeds size limit")
    text = raw.decode("utf-8-sig")
    if fmt == "jsonl":
        records = [json.loads(line) for line in text.split("\n") if line.strip()]
    elif fmt == "json":
        records = json.loads(text)
        if items_path:
            for part in items_path.split("."):
                records = (
                    records[int(part)] if isinstance(records, list) else records[part]
                )
        if isinstance(records, dict):
            records = next(
                (records[k] for k in ("items", "data", "results") if k in records), None
            )
    elif fmt == "csv":
        reader = csv.DictReader(io.StringIO(text), strict=True)
        if not reader.fieldnames or len(set(reader.fieldnames)) != len(
            reader.fieldnames
        ):
            raise ValueError("Missing or repeated CSV headers")
        records = list(reader)
        for record in records:
            if None in record or None in record.values():
                raise ValueError("Malformed CSV row")
            for flag in ("mentions_me", "mentions_owner"):
                if flag in record:
                    record[flag] = record[flag].strip().lower() in ("1", "true", "yes")
    elif fmt in ("rss", "atom"):
        if b"<!doctype" in raw.lower() or b"<!entity" in raw.lower():
            raise ValueError("DTD is not supported")
        root = ElementTree.fromstring(text)
        ns = {"a": "http://www.w3.org/2005/Atom"}
        if root.tag == "rss" and root.find("channel") is not None:
            records = [
                {
                    "id": node.findtext("guid") or node.findtext("link"),
                    "title": node.findtext("title", ""),
                    "link": node.findtext("link", ""),
                    "text": node.findtext("description", ""),
                }
                for node in root.findall("./channel/item")
            ]
        elif root.tag.endswith("}feed") or root.tag == "feed":
            records = []
            for e in root.findall("a:entry", ns) or root.findall("entry"):

                def ft(tag):
                    n = e.find("a:" + tag, ns)
                    if n is None:
                        n = e.find(tag)
                    return n.text if n is not None and n.text else ""

                link = ""
                for l in e.findall("a:link", ns) + e.findall("link"):
                    if l.get("rel") in (None, "alternate"):
                        link = l.get("href", "")
                        break
                records.append(
                    {
                        "id": ft("id") or link,
                        "title": ft("title"),
                        "link": link,
                        "text": ft("summary") or ft("content"),
                    }
                )
        else:
            raise ValueError("Unsupported feed root")
    else:
        raise ValueError("Unknown format")
    if not isinstance(records, list):
        raise ValueError("Source must be a list or items list")
    result = {}
    for row in records:
        if not isinstance(row, dict):
            raise ValueError("Every record must be an object")
        row = dict(row)
        json.dumps(row, ensure_ascii=False).encode("utf-8")
        if title_field != "title":
            row["title"] = row[title_field]
        if id_field != "id" and id_field not in row:
            raise ValueError("Missing mapped ID field")
        ident = row.get(id_field)
        if ident is None or (isinstance(ident, str) and not ident.strip()):
            ident = _auto_id(row)
        if type(ident) not in (str, int) or len(str(ident)) > 512:
            raise ValueError("id must be a short string or integer")
        row["id"] = ident
        if ident in result and result[ident] != row:
            raise ValueError("Conflicting payloads for the same id")
        result[ident] = row
    return result.values()


DDL = """
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS seen (event_id TEXT PRIMARY KEY, last_seen REAL NOT NULL);
CREATE TABLE IF NOT EXISTS inbox (
  event_id TEXT PRIMARY KEY, created_at REAL NOT NULL, payload TEXT NOT NULL,
  delivery TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
  retry_at REAL NOT NULL DEFAULT 0, last_error TEXT
);
CREATE TABLE IF NOT EXISTS alerts (
  topic TEXT PRIMARY KEY, opened_at REAL NOT NULL, detail TEXT NOT NULL,
  resolved_at REAL
);
"""


def db(path):
    c = sqlite3.connect(str(path), isolation_level=None, timeout=1)
    c.row_factory = sqlite3.Row
    return c


def get(c, key, default=None):
    row = c.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
    return default if row is None else row[0]


def put(c, key, value):
    c.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, str(value)))


def alert(c, topic, now, detail):
    c.execute(
        """INSERT INTO alerts VALUES (?, ?, ?, NULL)
                 ON CONFLICT(topic) DO UPDATE SET opened_at=excluded.opened_at,
                 detail=excluded.detail, resolved_at=NULL WHERE alerts.resolved_at IS NOT NULL""",
        (topic, now, detail),
    )


def clear(c, topic, now):
    c.execute(
        "UPDATE alerts SET resolved_at=? WHERE topic=? AND resolved_at IS NULL",
        (now, topic),
    )
    c.execute(
        "DELETE FROM meta WHERE k=? OR k GLOB ?",
        (f"alert_notified:{topic}", f"alert_notified:{topic}:*"),
    )


def match(row, keyword, rule="default", target=None):
    if target and row.get("target") != target:
        return False
    flags = {
        "mention": row.get("mentions_me") is True,
        "owner": row.get("mentions_owner") is True,
        "blocked": row.get("status") == "blocked",
        "keyword": bool(
            keyword
            and keyword.casefold()
            in " ".join(
                str(row.get(k, "")) for k in ("title", "text", "body", "summary")
            ).casefold()
        ),
    }
    if rule == "default":
        return any(flags.values())
    if rule == "all":
        return True
    return flags[rule]


def identity(stream, ident):
    return hashlib.sha256(
        json.dumps([stream, ident], separators=(",", ":")).encode()
    ).hexdigest()


def clean(row, context=False):
    # Drop all other fields. Do not route credentials, raw messages, or private records.
    # Only expose configured-public title and an optional query-free HTTPS link.
    payload = {"id": row["id"], "title": str(row.get("title", ""))[:400]}
    link = row.get("link")
    if isinstance(link, str):
        try:
            u = urlsplit(https(link))
            if not u.query:
                payload["link"] = link[:1000]
        except ValueError:
            pass
    if context and isinstance(row.get("public_context"), str):
        payload["context"] = row["public_context"][:500]
    return payload


def safe_fetch(source, fmt, **kw):
    return read_source(source, fmt, **kw)


def poll(
    c,
    *,
    source,
    fmt,
    stream,
    keyword=None,
    include_existing=False,
    remote=False,
    retain_days=30,
    now=None,
    fetch=safe_fetch,
    fetch_kw=None,
    rule="default",
    target=None,
    context=False,
):
    now = time.time() if now is None else now
    key = hashlib.sha256(
        json.dumps(
            ["v2", stream, source, fmt, keyword, fetch_kw, rule, target, context],
            sort_keys=True,
            default=str,
        ).encode()
    ).hexdigest()
    c.execute("BEGIN IMMEDIATE")
    try:
        if get(c, "binding") not in (None, key):
            raise ValueError(
                "Settings changed; create a separate DB or restore previous settings"
            )
        put(c, "binding", key)
        put(c, "last_attempt", now)
        put(c, "polls", int(get(c, "polls", 0)) + 1)
        if float(get(c, "poll_after", 0)) > now:
            c.commit()
            return {
                "state": "backoff",
                "queued": 0,
                "failure_count": int(get(c, "source_failures", 0)),
                "retry_at": float(get(c, "poll_after")),
            }
        put(c, "fetch_attempts", int(get(c, "fetch_attempts", 0)) + 1)
        try:
            rows = list(fetch(source, fmt, **(fetch_kw or {})))
        except Exception as exc:
            count = int(get(c, "source_failures", 0)) + 1
            put(c, "source_failures", count)
            put(c, "poll_after", now + min(1800, 30 * 2 ** min(count - 1, 6)))
            reason = failure_label(exc)
            if count >= 3 or reason in ("HTTP401", "HTTP403"):
                alert(c, "source", now, reason)
            c.commit()
            return {
                "state": "source_error",
                "queued": 0,
                "failure_count": count,
                "error": reason,
            }
        baseline = get(c, "baseline") is None and not include_existing
        queued = 0
        for row in rows:
            eid = identity(stream, row["id"])
            old = c.execute("SELECT 1 FROM seen WHERE event_id=?", (eid,)).fetchone()
            c.execute("INSERT OR REPLACE INTO seen VALUES (?,?)", (eid, now))
            if old or baseline or not match(row, keyword, rule, target):
                continue
            added = c.execute(
                "INSERT OR IGNORE INTO inbox(event_id,created_at,payload,delivery) VALUES (?,?,?,?)",
                (
                    eid,
                    now,
                    json.dumps(clean(row, context), ensure_ascii=False),
                    "pending" if remote else "local",
                ),
            )
            queued += added.rowcount
        c.execute("DELETE FROM seen WHERE last_seen < ?", (now - retain_days * 86400,))

        put(c, "baseline", 1)
        put(c, "poll_after", 0)
        put(c, "source_failures", 0)
        put(c, "hits", int(get(c, "hits", 0)) + queued)
        put(c, "last_success", now)
        clear(c, "source", now)
        clear(c, "stale", now)
        put(c, "fetch_successes", int(get(c, "fetch_successes", 0)) + 1)
        c.commit()
        return {"state": "baseline" if baseline else "ok", "queued": queued}
    except BaseException:
        c.rollback()
        raise


def drain(c, deliver, *, now=None, batch=10):
    now = time.time() if now is None else now
    c.execute("BEGIN IMMEDIATE")
    try:
        rows = c.execute(
            """SELECT * FROM inbox WHERE delivery='pending' AND retry_at<=?
                            ORDER BY created_at,event_id LIMIT ?""",
            (now, batch),
        ).fetchall()
        if rows and now < float(get(c, "delivery_after", 0)):
            c.commit()
            return {"acked": 0, "failed": 0}
        acked = failed = 0
        for row in rows:
            put(c, "delivery_attempts", int(get(c, "delivery_attempts", 0)) + 1)
            try:
                deliver(row["event_id"], json.loads(row["payload"]))
            except Exception as exc:
                rounds = row["attempts"] + 1
                delay = min(1800, 30 * 2 ** min(rounds - 1, 6))
                c.execute(
                    "UPDATE inbox SET attempts=?,retry_at=?,last_error=? WHERE event_id=?",
                    (rounds, now + delay, type(exc).__name__, row["event_id"]),
                )
                put(c, "delivery_after", now + delay)
                if rounds >= 3:
                    alert(c, "delivery", now, type(exc).__name__)
                failed += 1
                break  # Do not hammer an unhealthy shared endpoint.
            else:
                c.execute(
                    "UPDATE inbox SET delivery='acked',last_error=NULL WHERE event_id=?",
                    (row["event_id"],),
                )
                acked += 1
        if not c.execute(
            "SELECT 1 FROM inbox WHERE delivery='pending' AND attempts>=3"
        ).fetchone():
            clear(c, "delivery", now)
        c.commit()
        return {"acked": acked, "failed": failed}
    except BaseException:
        c.rollback()
        raise


def webhook(url, token):
    https(url)

    def deliver(eid, payload):
        return request(
            url,
            json.dumps({"event_id": eid, "data": payload}).encode(),
            {
                "Content-Type": "application/json",
                "Idempotency-Key": eid,
                "Authorization": "Bearer " + token,
            },
        )

    return deliver


def inspect(path, stale_seconds, now=None):
    now = time.time() if now is None else now
    with closing(
        sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
    ) as c:
        last = get(c, "last_success")
        active = c.execute(
            "SELECT topic FROM alerts WHERE resolved_at IS NULL ORDER BY topic"
        ).fetchall()
        return {
            "stale": last is None or now - float(last) > stale_seconds,
            "last_success_utc_epoch": float(last) if last is not None else None,
            "active_alerts": [row[0] for row in active],
            "inbox": dict(
                c.execute("SELECT delivery,COUNT(*) FROM inbox GROUP BY delivery")
            ),
        }


def stats(path):
    with closing(
        sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    ) as c:
        c.execute("BEGIN")
        counts = {
            key: int(get(c, key, 0))
            for key in (
                "polls",
                "fetch_attempts",
                "fetch_successes",
                "delivery_attempts",
            )
        }
        counts["queued_events"] = int(get(c, "hits", 0))
        counts["inbox"] = dict(
            c.execute("SELECT delivery,COUNT(*) FROM inbox GROUP BY delivery")
        )
        counts["backoff_rounds"] = counts["polls"] - counts["fetch_attempts"]
        counts["note"] = (
            "Cumulative local counters. Obtain actual model runs and completions from the receiver."
        )
        return counts


def failure_label(exc):
    code = getattr(exc, "code", None)
    return f"HTTP{code}" if isinstance(code, int) else type(exc).__name__


def send_email(msg):
    env = os.environ
    em = EmailMessage()
    em["Subject"] = msg
    em["From"] = env["PAGENT_SMTP_FROM"]
    em["To"] = env["PAGENT_SMTP_TO"]
    em.set_content(msg)
    with smtplib.SMTP(
        env["PAGENT_SMTP_HOST"], int(env.get("PAGENT_SMTP_PORT", "587")), timeout=15
    ) as client:
        client.starttls(context=ssl.create_default_context())
        if env.get("PAGENT_SMTP_USER"):
            client.login(env["PAGENT_SMTP_USER"], env["PAGENT_SMTP_PASS"])
        if client.send_message(em):
            raise OSError("Recipient rejected")


def emit_alert(channel, value, topic, detail):
    msg = f"[PAgent哨兵告警] {topic}: {detail}"
    if channel == "file":
        with open(value, "a", encoding="utf-8") as f:
            f.write(msg + "\n")
    elif channel == "email":
        send_email(msg)
    elif channel == "webhook":
        headers = {"Content-Type": "application/json"}
        token = os.getenv("PAGENT_ALERT_TOKEN")
        if token:
            headers["Authorization"] = "Bearer " + token
        request(
            value,
            json.dumps({"alert": topic, "detail": detail, "text": msg}).encode(),
            headers,
        )
    else:
        raise ValueError("Unknown alert channel")


def notify_alerts(c, channels, now=None, errors=None):
    """One successful notification per channel per incident. Failures remain retryable."""
    now = time.time() if now is None else now
    sent = []
    c.execute("BEGIN IMMEDIATE")
    try:
        rows = c.execute(
            "SELECT topic,detail FROM alerts WHERE resolved_at IS NULL ORDER BY topic"
        ).fetchall()
        for topic, detail in rows:
            for channel, value in channels.items():
                marker = f"alert_notified:{topic}:{channel}"
                if get(c, marker):
                    continue
                try:
                    emit_alert(channel, value, topic, detail)
                except Exception as exc:
                    if errors is not None:
                        errors.append(f"{channel}:{failure_label(exc)}")
                    continue
                put(c, marker, now)
                if topic not in sent:
                    sent.append(topic)
        c.commit()
        return sent
    except BaseException:
        c.rollback()
        raise


def wake_command(cmd):
    # Accept JSON argv only. Never interpolate source content or invoke a shell.
    args = json.loads(cmd)
    if (
        not isinstance(args, list)
        or not args
        or not all(isinstance(a, str) for a in args)
    ):
        raise ValueError("Expected JSON argv")
    win_abs = len(args[0]) > 2 and args[0][1] == ":" and args[0][2] in "\\/"
    if not Path(args[0]).is_absolute() and not win_abs:
        raise ValueError("Expected absolute path to executable")
    if args[0].lower().endswith((".cmd", ".bat")):
        # Windows batch receivers: run via cmd.exe explicitly (no shell
        # interpolation of event data; payload still arrives on stdin).
        # Extra argv items are passed through as %1, %2, ... -- keep them
        # free of quotes/metacharacters, cmd.exe re-parses its line.
        comspec = os.environ.get("COMSPEC") or r"C:\Windows\System32\cmd.exe"
        args = [comspec, "/d", "/c", args[0]] + args[1:]

    def deliver(eid, payload):
        data = json.dumps(
            {"event_id": eid, "data": payload}, ensure_ascii=False
        ).encode()
        subprocess.run(
            args,
            input=data,
            check=True,
            timeout=120,
            shell=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    return deliver


def demo():
    with tempfile.TemporaryDirectory(prefix="pa-sentinel-demo-") as folder:
        path = Path(folder)
        feed = path / "feed.jsonl"
        dbpath = path / "demo.sqlite"
        feed.write_text(
            '{"id": 1, "title": "旧条目", "mentions_me": true}\n', encoding="utf-8"
        )
        with closing(db(dbpath)) as c:
            c.executescript(DDL)
            kwargs = dict(source=str(feed), fmt="jsonl", stream="demo")
            first = poll(c, **kwargs, now=100)
            with feed.open("a", encoding="utf-8") as f:
                f.write(
                    '{"id": 2, "title": "普通新条目"}\n{"id": 3, "title": "定向新条目", "mentions_me": true}\n'
                )
            results = [first, poll(c, **kwargs, now=101), poll(c, **kwargs, now=102)]
            feed.unlink()  # Only the synthetic fixture created above.
            failures = [poll(c, **kwargs, now=t) for t in (120, 150, 210)]
            report = inspect(dbpath, 50, now=211)
            if (
                [x["queued"] for x in results] != [0, 1, 0]
                or not report["stale"]
                or report["active_alerts"] != ["source"]
                or report["inbox"] != {"local": 1}
            ):
                raise RuntimeError("demo assertions failed")
            print(
                json.dumps(
                    {
                        "demo": "PASS",
                        "rounds": results,
                        "failures": failures,
                        "watch": report,
                    },
                    ensure_ascii=False,
                )
            )
    return 0


def alert_channels(opts):
    channels, errors = {}, []
    if opts.alert_file:
        channels["file"] = opts.alert_file
    if opts.alert_email:
        names = ["HOST", "FROM", "TO"]
        if os.getenv("PAGENT_SMTP_USER") or os.getenv("PAGENT_SMTP_PASS"):
            names.extend(["USER", "PASS"])
        missing = [k for k in names if not os.getenv("PAGENT_SMTP_" + k)]
        port = os.getenv("PAGENT_SMTP_PORT", "587")
        if missing:
            errors.append("email:missing:" + ",".join(missing))
        elif (
            not port.isascii()
            or not port.isdecimal()
            or len(port) > 5
            or not 1 <= int(port) <= 65535
        ):
            errors.append("email:invalid_port")
        else:
            channels["email"] = True
    if opts.alert_webhook_env is not None:
        try:
            channels["webhook"] = https(os.getenv(opts.alert_webhook_env, ""))
        except ValueError:
            errors.append("webhook:missing_or_invalid_url")
    return channels, errors


def watch(opts, channels, errors):
    now = time.time()
    path = opts.db
    try:
        with closing(
            sqlite3.connect(
                path.resolve().as_uri() + "?mode=rw",
                uri=True,
                isolation_level=None,
                timeout=2,
            )
        ) as c:
            c.execute("BEGIN IMMEDIATE")
            now = time.time()
            last = get(c, "last_success")
            if last is None or now - float(last) > opts.stale_seconds:
                alert(c, "stale", now, "heartbeat stale")
            else:
                clear(c, "stale", now)
            c.commit()
            report = inspect(path, opts.stale_seconds, now)
            if channels:
                try:
                    report["alerts_sent"] = notify_alerts(c, channels, now, errors)
                except sqlite3.Error:
                    errors.append("monitor:notification_busy")
    except (sqlite3.Error, OSError, ValueError):
        report = {
            "state": "monitor_unavailable",
            "stale": None,
            "active_alerts": ["monitor_unavailable"],
        }
        for name, value in channels.items():
            try:
                emit_alert(name, value, "monitor_unavailable", "state inaccessible")
            except Exception as exc:
                errors.append(f"{name}:{failure_label(exc)}")
    report["alert_errors"] = errors
    print(json.dumps(report))
    return 2 if report["stale"] or report["active_alerts"] or errors else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--demo", action="store_true")
    mode.add_argument("--watch", action="store_true")
    mode.add_argument("--inbox", action="store_true")
    mode.add_argument("--stats", action="store_true")
    parser.add_argument("--db", type=Path)
    parser.add_argument("--source", help="User-approved public HTTPS URL or local file")
    parser.add_argument(
        "--format", choices=("jsonl", "json", "rss", "atom", "csv"), default="jsonl"
    )
    parser.add_argument("--id-field", default="id")
    parser.add_argument("--title-field", default="title")
    parser.add_argument("--items-path", help="JSON nested list path, e.g. data.items")
    parser.add_argument(
        "--loop",
        type=int,
        metavar="SECONDS",
        help="Resident polling interval; omit for single run",
    )
    parser.add_argument(
        "--max-rounds",
        type=int,
        default=0,
        help="With --loop, stop after N rounds (acceptance)",
    )
    parser.add_argument(
        "--rule",
        choices=("default", "all", "mention", "owner", "blocked", "keyword"),
        default="default",
    )
    parser.add_argument(
        "--target", help="Require exact target before matching any rule"
    )
    parser.add_argument(
        "--with-context",
        action="store_true",
        help="Include only pre-approved public_context (500 chars)",
    )
    wake = parser.add_mutually_exclusive_group()
    wake.add_argument(
        "--wake-cmd-env",
        metavar="NAME",
        help="Env var holding JSON argv to wake the PAgent on hits",
    )
    parser.add_argument("--alert-webhook-env", metavar="NAME")
    parser.add_argument("--alert-email", action="store_true")
    parser.add_argument("--alert-file", help="Append alerts to this file")
    parser.add_argument(
        "--stream", default="default", help="Stable name; dedicate one DB to one source"
    )
    parser.add_argument(
        "--keyword", help="Optional title and body filter, useful for RSS"
    )
    parser.add_argument(
        "--include-existing",
        action="store_true",
        help="Replay current snapshot on first successful run only",
    )
    parser.add_argument("--stale-seconds", type=int, default=900)
    wake.add_argument(
        "--webhook-env",
        metavar="NAME",
        help="Read the user-approved HTTPS endpoint from this variable",
    )
    opts = parser.parse_args(argv)
    if opts.demo:
        return demo()
    if not opts.db or opts.stale_seconds <= 0:
        parser.error("Provide --db and a positive stale age")
    if (
        (opts.loop is not None and opts.loop < 1)
        or opts.max_rounds < 0
        or (opts.max_rounds and not opts.loop)
    ):
        parser.error("Invalid loop interval or round count")
    if opts.rule == "keyword" and not (opts.keyword or "").strip():
        parser.error("Provide --keyword")
    if opts.target is not None and not opts.target.strip():
        parser.error("Provide a non-empty --target")
    if opts.alert_file and Path(opts.alert_file).resolve() == opts.db.resolve():
        parser.error("Use a separate alert file")
    if opts.watch:
        return watch(opts, *alert_channels(opts))
    if opts.stats or opts.inbox:
        try:
            if opts.stats:
                data = stats(opts.db)
            else:
                with closing(
                    sqlite3.connect(opts.db.resolve().as_uri() + "?mode=ro", uri=True)
                ) as c:
                    c.row_factory = sqlite3.Row
                    rows = c.execute(
                        "SELECT event_id,created_at,payload,delivery,attempts,retry_at,last_error FROM inbox ORDER BY created_at DESC,rowid DESC LIMIT 20"
                    ).fetchall()
                    data = [
                        dict(row, payload=json.loads(row["payload"])) for row in rows
                    ]
            print(json.dumps(data))
            return 0
        except (sqlite3.Error, ValueError, OSError):
            print('{"state":"monitor_unavailable"}')
            return 2
    if not opts.source:
        parser.error("Provide --source for poll mode")
    if not opts.source.startswith("https://"):
        if "://" in opts.source:
            parser.error("Remote sources must use HTTPS")
        opts.source = str(Path(opts.source).resolve())
        if Path(opts.source) == opts.db.resolve() or (
            opts.alert_file and Path(opts.alert_file).resolve() == Path(opts.source)
        ):
            parser.error("Keep input, database and alert file separate")
    destination = None
    route = "local"
    try:
        if opts.wake_cmd_env is not None:
            cmd = os.environ[opts.wake_cmd_env]
            destination = wake_command(cmd)
            route = "command:" + cmd
        elif opts.webhook_env is not None:
            url = os.environ[opts.webhook_env]
            token = os.environ["PAGENT_WEBHOOK_TOKEN"]
            if not token.strip():
                raise ValueError()
            destination = webhook(url, token)
            route = "webhook:" + url
    except (KeyError, ValueError, TypeError):
        parser.error("Check endpoint/token or local JSON command configuration")
    stream = opts.stream + "/" + hashlib.sha256(route.encode()).hexdigest()
    fetch_kw = {
        "id_field": opts.id_field,
        "title_field": opts.title_field,
        "items_path": opts.items_path,
    }
    rounds = 0
    while True:
        rounds += 1
        channels, errors = alert_channels(opts)
        result = {}
        try:
            with closing(db(opts.db)) as c:
                c.executescript(DDL)
                result = poll(
                    c,
                    source=opts.source,
                    fmt=opts.format,
                    stream=stream,
                    keyword=opts.keyword,
                    include_existing=opts.include_existing,
                    remote=destination is not None,
                    fetch_kw=fetch_kw,
                    rule=opts.rule,
                    target=opts.target,
                    context=opts.with_context,
                )
                if destination:
                    result.update(drain(c, destination))
                    result["retry_pending"] = c.execute(
                        "SELECT COUNT(*) FROM inbox WHERE delivery='pending' AND attempts>0"
                    ).fetchone()[0]
                if channels:
                    result["alerts_sent"] = notify_alerts(c, channels, errors=errors)
                result["active_alerts"] = [
                    r[0]
                    for r in c.execute(
                        "SELECT topic FROM alerts WHERE resolved_at IS NULL ORDER BY topic"
                    )
                ]
        except (sqlite3.Error, ValueError, OSError) as exc:
            result["state"] = "busy" if "locked" in str(exc) else "state_error"
            result["error"] = type(exc).__name__
        result["alert_errors"] = errors
        print(json.dumps(result), flush=True)
        if not opts.loop or (opts.max_rounds and rounds >= opts.max_rounds):
            if errors or result["state"] == "state_error":
                return 2
            return int(
                result["state"] not in ("baseline", "ok")
                or bool(
                    result.get("failed")
                    or result.get("retry_pending")
                    or result.get("active_alerts")
                )
            )
        time.sleep(opts.loop)


if __name__ == "__main__":
    sys.exit(main())
