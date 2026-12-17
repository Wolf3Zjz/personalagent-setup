#!/usr/bin/env python3
"""Read-only authenticated JSON API adapter template (stdlib only).

For APIs that need a token: the token is read from an environment
variable (injected by your scheduler's secret store), never from the
command line, a file in the repo, or chat. Writes sentinel-ready JSONL
atomically. The event id includes the version field (e.g. updated_at)
when present, else a content hash -- so a same-id status change still
produces a new event instead of staying silent.

Examples:
  MY_API_TOKEN=... python json_api.py --url https://api.example.com/tickets \
      --token-env MY_API_TOKEN --items-path data.items \
      --id-field id --title-field title --status-field status \
      --target-field assignee --version-field updated_at --out tickets.jsonl
  python json_api.py --input-file fixture.json --out tickets.jsonl   # offline
"""
import argparse
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path
from urllib.request import HTTPRedirectHandler, Request, build_opener

LIMIT = 2 * 1024 * 1024


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(url, token=None, scheme="Bearer"):
    if not url.startswith("https://"):
        raise ValueError("Use an https:// API URL")
    headers = {"Accept": "application/json",
               "User-Agent": "personalagent-setup-adapter"}
    if token:
        headers["Authorization"] = (scheme + " " + token) if scheme else token
    with build_opener(_NoRedirect()).open(Request(url, headers=headers), timeout=15) as r:
        if not 200 <= r.status < 300:
            raise OSError("HTTP %s" % r.status)
        data = r.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("Response exceeds 2 MiB limit")
    return data


def dig(obj, path):
    cur = obj
    for part in (path or "").split("."):
        if not part:
            continue
        cur = cur[int(part)] if isinstance(cur, list) else cur[part]
    return cur


def to_events(payload, a):
    records = dig(payload, a.items_path) if a.items_path else payload
    if isinstance(records, dict):
        records = next((records[k] for k in ("items", "data", "results")
                        if k in records), None)
    if not isinstance(records, list):
        raise ValueError("No item list found; set --items-path")
    events = []
    for row in records:
        base = str(dig(row, a.id_field))
        version = str(dig(row, a.version_field)) if a.version_field else ""
        if not version:
            version = hashlib.sha256(
                json.dumps(row, ensure_ascii=False, sort_keys=True).encode()
            ).hexdigest()[:12]
        e = {"id": "%s:%s" % (base, version),
             "title": str(dig(row, a.title_field) or "")}
        if a.status_field:
            e["status"] = str(dig(row, a.status_field) or "")
        if a.target_field:
            e["target"] = str(dig(row, a.target_field) or "")
        if a.link_field:
            e["link"] = str(dig(row, a.link_field) or "")
        if a.version_field:
            e["ts"] = version
        events.append(e)
    return events


def write_jsonl(events, out):
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(out.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            for e in events:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
        os.replace(tmp, out)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", required=True)
    p.add_argument("--url", help="https API URL")
    p.add_argument("--input-file", help="read a saved JSON response instead (offline test)")
    p.add_argument("--token-env", default="",
                   help="env var holding the API token; required with --url unless the API is public")
    p.add_argument("--auth-scheme", default="Bearer", help="Authorization scheme ('' = raw token)")
    p.add_argument("--items-path", default="", help="dot path to the item list, e.g. data.items")
    p.add_argument("--id-field", default="id")
    p.add_argument("--title-field", default="title")
    p.add_argument("--status-field", default="")
    p.add_argument("--target-field", default="")
    p.add_argument("--link-field", default="")
    p.add_argument("--version-field", default="",
                   help="field that changes on update, e.g. updated_at (else content hash)")
    a = p.parse_args(argv)
    if bool(a.url) == bool(a.input_file):
        p.error("give exactly one of --url / --input-file")
    if a.input_file:
        raw = Path(a.input_file).read_bytes()
    else:
        token = None
        if a.token_env:
            token = os.environ.get(a.token_env)
            if not token:
                raise SystemExit("env var %s is empty; inject the token via your secret store" % a.token_env)
        raw = fetch(a.url, token, a.auth_scheme)
    events = to_events(json.loads(raw.decode("utf-8-sig")), a)
    write_jsonl(events, a.out)
    print(json.dumps({"adapter": "json_api", "events": len(events), "out": a.out}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
