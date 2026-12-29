#!/usr/bin/env python3
"""Diff-based PR safety gate (stdlib only, no network, no secrets).

Fails (exit 1) when a unified diff:
  1. Adds Hyperliquid mainnet non-`/info` URLs or non-guard `MAINNET_API_URL` references.
  2. Removes `assert_testnet_url` or `assert_paper_only` (net count per diff decreases),
     or removes their `raise PermissionError` / `raise ValueError` enforcement lines.
  3. Adds signing / private-key code in paper venue paths (`src/autotrader/venues/`,
     `src/autotrader/venue_paper.py`) or adds core order-signing code in a newly added
     file under `src/`.

Read-only market data from `https://api.hyperliquid.xyz/info` is explicitly allowed.
Existing real-order modules (Polymarket live, Hyperliquid testnet) can be edited as long
as guards stay intact and mainnet order URLs are not introduced.

Usage:
  python scripts/pr_safety_check.py --base <base_sha> --head <head_sha>
  python scripts/pr_safety_check.py --diff-file my.diff
"""
import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field

HL_MAINNET_URL_RE = re.compile(r"https?://api\.hyperliquid\.xyz[^\s\"'`<>)]+|https?://api\.hyperliquid\.xyz(?=[\s\"'`<>)?]|$)")
HL_MAINNET_CONST_RE = re.compile(r"\b(?:C|constants)\.MAINNET_API_URL\b")

PAPER_VENUE_PREFIX = "src/autotrader/venues/"
PAPER_ENGINE_FILE = "src/autotrader/venue_paper.py"

CORE_SIGN_PATTERNS = [
    re.compile(r"\bsign_transaction\b"),
    re.compile(r"\bsign_message\b"),
    re.compile(r"\bAccount\.from_key\s*\("),
    re.compile(r"\bfrom\s+hyperliquid\.exchange\s+import\b"),
    re.compile(r"\bExchange\s*\("),
]
VENUE_SIGN_PATTERNS = CORE_SIGN_PATTERNS + [
    re.compile(r"\beth_account\b"),
    re.compile(r"\bprivate_key\b", re.IGNORECASE),
]


@dataclass
class FileDiff:
    path: str = ""
    is_new: bool = False
    added: list = field(default_factory=list)
    removed: list = field(default_factory=list)


def parse_diff(diff_text):
    files = []
    cur = None
    old_path = None
    in_hunk = False

    for raw in diff_text.splitlines():
        if raw.startswith("diff --git "):
            cur = FileDiff()
            files.append(cur)
            old_path = None
            in_hunk = False
            continue
        if cur is None:
            if raw.startswith("--- ") or raw.startswith("+++ "):
                cur = FileDiff()
                files.append(cur)
            else:
                continue
        if raw.startswith("--- "):
            old_path = raw[4:].strip()
            if old_path.startswith("a/"):
                old_path = old_path[2:]
            if old_path == "/dev/null":
                cur.is_new = True
            elif not cur.path:
                cur.path = old_path
            in_hunk = False
            continue
        if raw.startswith("+++ ") and not in_hunk:
            new_path = raw[4:].strip()
            if new_path.startswith("b/"):
                new_path = new_path[2:]
            if new_path != "/dev/null":
                cur.path = new_path
            in_hunk = False
            continue
        if raw.startswith("@@"):
            in_hunk = True
            continue
        if not in_hunk:
            if raw.startswith("new file mode"):
                cur.is_new = True
            continue
        if raw.startswith("+"):
            cur.added.append(raw[1:])
        elif raw.startswith("-"):
            cur.removed.append(raw[1:])
    return [f for f in files if f.path]


def _is_comment(line):
    return line.strip().startswith("#")


def _check_mainnet_urls(f, findings):
    for line in f.added:
        if _is_comment(line):
            continue
        for m in HL_MAINNET_URL_RE.finditer(line):
            url = m.group(0).rstrip(".,;")
            rest = url.split("api.hyperliquid.xyz", 1)[1]
            if not (rest == "/info" or rest.startswith("/info?") or rest.startswith("/info/")):
                findings.append({
                    "rule": "mainnet_url",
                    "file": f.path,
                    "detail": f"Added non-read-only Hyperliquid mainnet URL: {url} (only https://api.hyperliquid.xyz/info market data is allowed)",
                })
        if HL_MAINNET_CONST_RE.search(line) and not _is_comment(line):
            if not ("== C.MAINNET_API_URL" in line or "!= C.MAINNET_API_URL" in line):
                findings.append({
                    "rule": "mainnet_url",
                    "file": f.path,
                    "detail": "Added reference to Hyperliquid MAINNET_API_URL outside guard equality check",
                })


def _check_guard_removals(files, findings):
    for guard in ("assert_testnet_url", "assert_paper_only"):
        removed = sum(line.count(guard) for f in files for line in f.removed if not _is_comment(line))
        added = sum(line.count(guard) for f in files for line in f.added if not _is_comment(line))
        if removed > added:
            findings.append({
                "rule": "guard_removed",
                "file": "*",
                "detail": f"Diff reduces occurrences of {guard} ({removed} removed vs {added} added). Guards must not be removed or bypassed.",
            })
    for f in files:
        if f.path == PAPER_VENUE_PREFIX + "base.py":
            rem = sum(1 for l in f.removed if "raise PermissionError" in l)
            add = sum(1 for l in f.added if "raise PermissionError" in l)
            if rem > add:
                findings.append({
                    "rule": "guard_removed",
                    "file": f.path,
                    "detail": "Removes `raise PermissionError` from assert_paper_only enforcement",
                })
        if f.path == "src/autotrader/live_hl_testnet.py":
            rem = sum(1 for l in f.removed if "raise ValueError" in l)
            add = sum(1 for l in f.added if "raise ValueError" in l)
            if rem > add:
                findings.append({
                    "rule": "guard_removed",
                    "file": f.path,
                    "detail": "Removes `raise ValueError` from assert_testnet_url enforcement",
                })


def _check_signing(files, findings):
    for f in files:
        is_venue = f.path.startswith(PAPER_VENUE_PREFIX) or f.path == PAPER_ENGINE_FILE
        is_new_src = f.is_new and f.path.startswith("src/")
        if not (is_venue or is_new_src):
            continue
        patterns = VENUE_SIGN_PATTERNS if is_venue else CORE_SIGN_PATTERNS
        for line in f.added:
            if _is_comment(line):
                continue
            if any(p.search(line) for p in patterns):
                scope = "paper venue code" if is_venue else "a newly added src/ file"
                findings.append({
                    "rule": "order_signing",
                    "file": f.path,
                    "detail": f"Adds order-signing / private-key construct in {scope}: {line.strip()[:120]}",
                })


def check_diff(diff_text):
    files = parse_diff(diff_text)
    findings = []
    for f in files:
        _check_mainnet_urls(f, findings)
    _check_guard_removals(files, findings)
    _check_signing(files, findings)
    return findings


def render_markdown(findings, base="", head=""):
    lines = ["## PR Safety Check", ""]
    if findings:
        lines.append(f"**FAILED** — {len(findings)} safety finding(s). Mainnet order endpoints, guard removals, and order signing are blocked.")
        lines.append("")
        lines.append("| Rule | File | Detail |")
        lines.append("|---|---|---|")
        for f in findings:
            detail = f["detail"].replace("|", "\\|")
            lines.append(f"| `{f['rule']}` | `{f['file']}` | {detail} |")
    else:
        lines.append("**PASSED** — no mainnet order URLs, guard removals, or order-signing additions found in the PR diff.")
    if base and head:
        lines.append("")
        lines.append(f"Compared `{base[:12]}...{head[:12]}` via merge-base diff (`git diff base...head`).")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--base", default=os.environ.get("PR_BASE_SHA") or "origin/main")
    ap.add_argument("--head", default=os.environ.get("PR_HEAD_SHA") or "HEAD")
    ap.add_argument("--diff-file", help="Read a unified diff from a file instead of running git diff")
    ap.add_argument("--summary-file", help="Append markdown report to this file (e.g. $GITHUB_STEP_SUMMARY)")
    ap.add_argument("--json-output", help="Write findings JSON to this path")
    args = ap.parse_args(argv)

    if args.diff_file:
        with open(args.diff_file, encoding="utf-8") as fh:
            diff_text = fh.read()
    else:
        proc = subprocess.run(
            ["git", "diff", f"{args.base}...{args.head}"],
            capture_output=True, text=True, check=False,
        )
        if proc.returncode != 0:
            print(f"git diff failed: {proc.stderr}", file=sys.stderr)
            return 2
        diff_text = proc.stdout

    findings = check_diff(diff_text)
    md = render_markdown(findings, args.base, args.head)
    print(md)
    if args.summary_file:
        with open(args.summary_file, "a", encoding="utf-8") as fh:
            fh.write(md + "\n")
    if args.json_output:
        with open(args.json_output, "w", encoding="utf-8") as fh:
            json.dump({"ok": not findings, "findings": findings}, fh, indent=2)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
