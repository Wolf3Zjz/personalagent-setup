#!/usr/bin/env python3
"""Merge approved bulletin JSONL into a single local draft. Fail closed on bad input."""

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from sentinel import LIMIT, request, https


class InputError(ValueError):
    pass


def parse_time(value):
    if not isinstance(value, str):
        raise ValueError()
    stamp = datetime.fromisoformat(
        value[:-1] + "+00:00" if value.endswith("Z") else value
    )
    if stamp.tzinfo is None:
        raise ValueError()
    return stamp.astimezone(timezone.utc)


def load(paths, max_age=None, now=None):
    now = now or datetime.now(timezone.utc)
    seen = {}
    for index, path in enumerate(paths, 1):
        with Path(path).open("rb") as f:
            raw = f.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise InputError(f"source {index}: over 2 MiB")
        for number, line in enumerate(raw.decode("utf-8-sig").split("\n"), 1):
            if not line.strip():
                continue
            where = f"source {index}, line {number}"
            try:
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError()
                for key in ("source", "title", "body"):
                    if not isinstance(row.get(key), str) or not row[key].strip():
                        raise ValueError()
                    if key != "body" and len(row[key].splitlines()) != 1:
                        raise ValueError()
                if (
                    type(row.get("priority", 5)) is not int
                    or not 1 <= row.get("priority", 5) <= 9
                ):
                    raise ValueError()
                if "id" in row and (
                    type(row["id"]) not in (int, str) or not str(row["id"]).strip()
                ):
                    raise ValueError()
                stamp = parse_time(row["ts"]) if "ts" in row else None
                if max_age is not None and (
                    stamp is None or not 0 <= (now - stamp).total_seconds() <= max_age
                ):
                    raise InputError(where + ": stale, future or missing ts")
            except InputError:
                raise
            except (ValueError, TypeError, OverflowError, RecursionError):
                raise InputError(where + ": invalid JSON or fields") from None
            key = (
                ("id", row["id"])
                if "id" in row
                else ("content", row["title"].strip(), row["body"].strip())
            )
            if key in seen:
                old = seen[key]
                if (old["title"].strip(), old["body"].strip()) != (
                    row["title"].strip(),
                    row["body"].strip(),
                ):
                    raise InputError(where + ": conflicting id")
                if order(old) <= order(row):
                    continue
            seen[key] = row
    return sorted(seen.values(), key=order)


def order(row):
    return (
        row.get("priority", 5),
        -parse_time(row["ts"]).timestamp() if row.get("ts") else float("inf"),
    )


def render(items, title="今日汇总"):
    lines = [f"# {title}", ""]
    for row in items:
        lines.extend(
            [
                f"## [{row['source']}] {row['title']}",
                row["body"].strip(),
                "更新于 "
                + row.get("ts", "时间未提供")
                + " · 编号 "
                + str(row.get("id", "无")),
                "",
            ]
        )
    return "\n".join(lines).strip() + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--source", action="append", required=True)
    ap.add_argument("--out", type=Path, help="New draft file (exclusive create)")
    ap.add_argument("--title", default="今日汇总")
    ap.add_argument("--max-age-seconds", type=int)
    ap.add_argument("--webhook-env")
    ap.add_argument(
        "--confirm-sha256", help="Approved draft SHA256, rechecked before POST"
    )
    opts = ap.parse_args(argv)
    if opts.max_age_seconds is not None and opts.max_age_seconds < 1:
        ap.error("Positive max age required")
    if opts.webhook_env is not None and not (
        opts.confirm_sha256 and opts.max_age_seconds
    ):
        ap.error("Send requires --confirm-sha256 and --max-age-seconds")
    result = {"sources": len(opts.source), "accepted": False}
    try:
        items = load(opts.source, opts.max_age_seconds)
        if not items:
            print(json.dumps(dict(result, items=0, state="empty")))
            return 0
        content = render(items, opts.title)
        data = content.encode()
        digest = hashlib.sha256(data).hexdigest()
        result.update(items=len(items), sha256=digest)
        if opts.webhook_env is not None:
            if digest != opts.confirm_sha256:
                raise InputError("draft changed or incorrect approval hash")
            url = https(os.environ[opts.webhook_env])
            token = os.environ["PAGENT_OUTLET_TOKEN"]
            if not token.strip():
                raise ValueError()
        if opts.out:
            with opts.out.open("xb") as f:
                f.write(data)
            result["draft_written"] = True
        if opts.webhook_env is not None:
            request(
                url,
                json.dumps({"text": content}, ensure_ascii=False).encode(),
                {
                    "Content-Type": "application/json",
                    "Authorization": "Bearer " + token,
                    "Idempotency-Key": digest,
                },
            )
            result["accepted"] = True
        print(json.dumps(result))
        return 0
    except Exception as exc:
        result["error"] = (
            str(exc) if isinstance(exc, InputError) else type(exc).__name__
        )
        print(json.dumps(result))
        return 1


if __name__ == "__main__":
    sys.exit(main())
