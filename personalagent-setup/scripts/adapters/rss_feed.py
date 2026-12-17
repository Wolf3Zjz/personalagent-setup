#!/usr/bin/env python3
"""Read-only RSS 2.0 / Atom adapter template (stdlib only).

Writes sentinel-ready JSONL atomically. The event id carries a short
content hash, so an edited entry (same guid, changed title/summary)
produces a NEW event id instead of staying silent.

Note: sentinel.py can also read a public RSS/Atom URL directly
(--format rss/atom). Use this adapter when you need the versioned-id
behaviour, a local snapshot file, or a feed behind your own fetch step.

Examples:
  python rss_feed.py --url https://example.com/feed.xml --out feed.jsonl
  python rss_feed.py --input-file feed.xml --out feed.jsonl   # offline
"""
import argparse
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree import ElementTree

LIMIT = 2 * 1024 * 1024
ATOM = {"a": "http://www.w3.org/2005/Atom"}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(url):
    if not url.startswith("https://"):
        raise ValueError("Use an https:// feed URL")
    req = Request(url, headers={"User-Agent": "personalagent-setup-adapter"})
    with build_opener(_NoRedirect()).open(req, timeout=15) as r:
        if not 200 <= r.status < 300:
            raise OSError("HTTP %s" % r.status)
        data = r.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("Feed exceeds 2 MiB limit")
    return data


def _versioned(base, title, updated, summary):
    h = hashlib.sha256("\0".join([title, updated, summary]).encode()).hexdigest()[:12]
    return "%s:%s" % (base, h)


def parse_feed(raw):
    if b"<!doctype" in raw.lower() or b"<!entity" in raw.lower():
        raise ValueError("DTD is not supported")
    root = ElementTree.fromstring(raw.decode("utf-8-sig"))
    events = []
    if root.tag == "rss" and root.find("channel") is not None:
        for n in root.findall("./channel/item"):
            title = n.findtext("title", "") or ""
            link = n.findtext("link", "") or ""
            base = n.findtext("guid") or link
            updated = n.findtext("pubDate", "") or ""
            summary = n.findtext("description", "") or ""
            events.append({"id": _versioned(base, title, updated, summary),
                           "title": title, "link": link,
                           "text": summary[:500], "ts": updated})
    elif root.tag.endswith("}feed") or root.tag == "feed":
        for e in root.findall("a:entry", ATOM) or root.findall("entry"):
            def ft(tag):
                node = e.find("a:" + tag, ATOM)
                if node is None:
                    node = e.find(tag)
                return (node.text or "") if node is not None else ""
            link_node = e.find("a:link", ATOM)
            if link_node is None:
                link_node = e.find("link")
            link = link_node.get("href", "") if link_node is not None else ""
            title, updated, summary = ft("title"), ft("updated"), ft("summary")
            base = ft("id") or link
            events.append({"id": _versioned(base, title, updated, summary),
                           "title": title, "link": link,
                           "text": summary[:500], "ts": updated})
    else:
        raise ValueError("Not an RSS 2.0 or Atom feed")
    return [e for e in events if e["id"].split(":")[0]]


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
    p.add_argument("--url", help="https feed URL")
    p.add_argument("--input-file", help="read a saved feed file instead (offline test)")
    a = p.parse_args(argv)
    if bool(a.url) == bool(a.input_file):
        p.error("give exactly one of --url / --input-file")
    raw = Path(a.input_file).read_bytes() if a.input_file else fetch(a.url)
    events = parse_feed(raw)
    write_jsonl(events, a.out)
    print(json.dumps({"adapter": "rss_feed", "events": len(events), "out": a.out}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
