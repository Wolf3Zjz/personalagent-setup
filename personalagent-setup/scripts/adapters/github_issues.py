#!/usr/bin/env python3
"""Read-only GitHub Issues adapter template (stdlib only).

Fetches issues and writes sentinel-ready JSONL atomically. The event id
includes updated_at, so a state/label change on the same issue number
produces a NEW event id and re-triggers the sentinel (same-id changes
otherwise stay silent).

Token (optional, raises rate limit / allows private repos) is read from
an environment variable only -- never pass it on the command line.

Examples:
  GITHUB_TOKEN=... python github_issues.py --repo owner/name --me mylogin --out issues.jsonl
  python github_issues.py --repo owner/name --label blocked --out issues.jsonl
  python github_issues.py --input-file fixture.json --repo owner/name --out issues.jsonl  # offline
"""
import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

LIMIT = 2 * 1024 * 1024


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(url, token=None):
    headers = {"Accept": "application/vnd.github+json",
               "User-Agent": "personalagent-setup-adapter"}
    if token:
        headers["Authorization"] = "Bearer " + token
    with build_opener(_NoRedirect()).open(Request(url, headers=headers), timeout=15) as r:
        if not 200 <= r.status < 300:
            raise OSError("HTTP %s" % r.status)
        data = r.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("Response exceeds 2 MiB limit")
    return data


def to_events(issues, repo, me=""):
    events = []
    for it in issues:
        if "pull_request" in it:  # /issues also returns PRs
            continue
        labels = [x.get("name", "") if isinstance(x, dict) else str(x)
                  for x in it.get("labels") or []]
        assignee = (it.get("assignee") or {}).get("login", "")
        updated = it.get("updated_at") or it.get("created_at") or ""
        events.append({
            # Versioned id: same issue, new updated_at -> new event.
            "id": "github:%s#%s:%s" % (repo, it["number"], updated),
            "task_id": "%s#%s" % (repo, it["number"]),
            "title": it.get("title", ""),
            "status": "blocked" if "blocked" in labels else it.get("state", ""),
            "target": assignee,
            "mentions_me": bool(me and assignee == me),
            "link": it.get("html_url", ""),
            "text": "labels: " + ", ".join(labels),
            "ts": updated,
        })
    return events


def write_jsonl(events, out):
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(out.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            for e in events:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
        os.replace(tmp, out)  # atomic: sentinel never sees a half file
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo", required=True, help="owner/name")
    p.add_argument("--out", required=True, help="output JSONL path")
    p.add_argument("--me", default="", help="your GitHub login; sets mentions_me")
    p.add_argument("--state", default="open", choices=["open", "closed", "all"])
    p.add_argument("--label", default="", help="only issues with this label")
    p.add_argument("--token-env", default="GITHUB_TOKEN",
                   help="env var holding the token (default GITHUB_TOKEN; absent = unauthenticated)")
    p.add_argument("--input-file", help="read a saved API JSON response instead of fetching (offline test)")
    a = p.parse_args(argv)
    if a.input_file:
        raw = Path(a.input_file).read_bytes()
    else:
        q = {"state": a.state, "per_page": "100", "sort": "updated", "direction": "desc"}
        if a.label:
            q["labels"] = a.label
        url = "https://api.github.com/repos/%s/issues?%s" % (
            "/".join(quote(s, safe="") for s in a.repo.split("/")), urlencode(q))
        raw = fetch(url, os.environ.get(a.token_env) or None)
    events = to_events(json.loads(raw.decode("utf-8-sig")), a.repo, a.me)
    write_jsonl(events, a.out)
    print(json.dumps({"adapter": "github_issues", "events": len(events), "out": a.out}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
