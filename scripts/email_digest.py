#!/usr/bin/env python3
"""Email the committed daily digest via the gog Gmail CLI.

Delivery decision (2026-10-25): email mode replaces the PDF artifact.
Recipient and scope are env-driven so the pipeline stays unattended:
- RSS_BREW_EMAIL_TO (required to send; comma-separated addresses)
- RSS_BREW_EMAIL_FROM_ACCOUNT (optional; gog --account, defaults to gog's default)

Body is the digest markdown as plain text. gog is non-interactive (stored
OAuth), unlike agently-cli whose two-phase confirmation cannot run unattended.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path


def main() -> None:
    ap = argparse.ArgumentParser(description="Email the daily digest via gog gmail send")
    ap.add_argument("--digest", required=True, help="Path to daily-digest-YYYY-MM-DD.md")
    ap.add_argument("--day", required=True, help="Digest day, e.g. 2026-10-25")
    ap.add_argument("--to", required=True, help="Comma-separated recipients")
    ap.add_argument("--account", default=None, help="gog --account (sender Gmail)")
    args = ap.parse_args()

    digest_path = Path(args.digest)
    if not digest_path.exists():
        print(f"[email_digest] digest not found: {digest_path}", file=sys.stderr)
        sys.exit(2)
    if not shutil.which("gog"):
        print("[email_digest] gog CLI not found on PATH", file=sys.stderr)
        sys.exit(2)

    subject = f"RSS-Brew Daily Digest — {args.day}"
    cmd = [
        "gog", "gmail", "send",
        "--to", args.to,
        "--subject", subject,
        "--body-file", str(digest_path),
    ]
    if args.account:
        cmd += ["--account", args.account]

    res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if res.returncode != 0:
        print(f"[email_digest] send failed (exit {res.returncode}): {res.stderr.strip()[:400]}", file=sys.stderr)
        sys.exit(1)
    print(f"[email_digest] sent {subject} -> {args.to}")


if __name__ == "__main__":
    main()
