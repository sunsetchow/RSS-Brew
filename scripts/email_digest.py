#!/usr/bin/env python3
"""Email the committed daily digest via the gog Gmail CLI.

Delivery decision (2026-10-25): email mode replaces the PDF artifact.
Recipient and scope are env-driven so the pipeline stays unattended:
- RSS_BREW_EMAIL_TO (required to send; comma-separated addresses)
- RSS_BREW_EMAIL_BCC (optional; comma-separated, sent as BCC so those
  recipients stay hidden from each other and from To: recipients)
- RSS_BREW_EMAIL_FROM_ACCOUNT (optional; gog --account, defaults to gog's default)

Body is the digest markdown as plain text. gog is non-interactive (stored
OAuth), unlike agently-cli whose two-phase confirmation cannot run unattended.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

import markdown

EMAIL_CSS = """
.kickerB { font-size:11px; letter-spacing:3px; text-transform:uppercase; color:#6b7280; margin-bottom:6px; }
.titleB { font-size:20px; font-weight:700; color:#111827; margin:0 0 18px; }
h2 { font-size:12px; letter-spacing:2px; text-transform:uppercase; color:#9ca3af; margin:24px 0 8px; padding-bottom:4px; border-bottom:1px solid #e5e7eb; }
h3 { font-size:15px; margin:16px 0 4px; color:#111827; }
p, li { font-size:13.5px; line-height:1.6; color:#374151; margin:6px 0; }
ul { padding-left:18px; margin:8px 0; }
a { color:#111827; text-decoration:underline; text-decoration-color:#f59e0b; text-underline-offset:2px; }
a:hover { text-decoration-color:#111827; }
strong { color:#111827; }
em { color:#6b7280; }
hr { border:none; border-top:1px solid #e5e7eb; margin:20px 0; }
code { background:#f3f4f6; padding:1px 5px; border-radius:4px; font-size:12px; }
.footer { font-size:11px; color:#9ca3af; margin-top:26px; padding-top:10px; border-top:1px solid #e5e7eb; }
"""


def render_html(md_text: str, day: str) -> str:
    content = markdown.markdown(md_text, extensions=["extra", "sane_lists"])
    footer = f'<div class="footer">RSS-Brew · scored by Jev, summarized by ARK · {day}</div>'
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<style>{EMAIL_CSS}</style></head>"
        "<body style='margin:0;padding:0;background:#ffffff;'>"
        "<div style='max-width:620px;margin:0 auto;background:#ffffff;"
        "padding:26px 34px 20px;border-top:6px solid #111;font-family:-apple-system,"
        "'Segoe UI',Helvetica,Arial,sans-serif;'>"
        f"<div class='kickerB'>The Briefing</div>"
        f"<div class='titleB'>Everything that mattered in tech &amp; VC — {day}</div>"
        f"{content}{footer}"
        "</div></body></html>"
    )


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
    md_text = digest_path.read_text(encoding="utf-8")
    html = render_html(md_text, args.day)
    cmd = [
        "gog", "gmail", "send",
        "--to", args.to,
        "--subject", subject,
        "--body-html", html,
    ]
    bcc = os.environ.get("RSS_BREW_EMAIL_BCC", "").strip()
    if bcc:
        cmd += ["--bcc", bcc]
    if args.account:
        cmd += ["--account", args.account]

    res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if res.returncode != 0:
        print(f"[email_digest] send failed (exit {res.returncode}): {res.stderr.strip()[:400]}", file=sys.stderr)
        sys.exit(1)
    print(f"[email_digest] sent {subject} -> {args.to}")


if __name__ == "__main__":
    main()
