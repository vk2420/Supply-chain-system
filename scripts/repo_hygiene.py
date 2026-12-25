#!/usr/bin/env python3
"""Repository hygiene check. Standard library only, runs offline.

Fails (exit 1) when a tracked file breaks one of these rules:

1. Blocked terms. Company names, site codes or anything else that must never
   appear in this public repo. The list itself is private: it is read from the
   SCA_BLOCKED_TERMS environment variable (comma or newline separated; in CI a
   repository secret) and from a local, git-ignored `.blocked-terms` file
   (one term per line). Matching ignores case.
2. Data files. No .csv, .xlsx, .xls, .parquet, .db or .sqlite files, except
   small synthetic examples under examples/.
3. Size. No tracked file over 2 MB.
4. Secrets. No .env files and no strings shaped like common API keys.
5. Links. Every relative link in README.md and docs/*.md points at a file
   that exists.

Usage:  python3 scripts/repo_hygiene.py [--root PATH]
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote

MAX_BYTES = 2 * 1024 * 1024
DATA_SUFFIXES = {".csv", ".xlsx", ".xls", ".parquet", ".db", ".sqlite", ".sqlite3"}
DATA_ALLOWED_DIRS = ("examples/",)
SECRET_PATTERNS = [
    ("Anthropic API key", re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}")),
    ("OpenAI API key", re.compile(r"sk-(?:proj-)?[A-Za-z0-9]{32,}")),
    ("GitHub token", re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}")),
    ("AWS access key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("Google API key", re.compile(r"AIza[0-9A-Za-z_\-]{35}")),
]
LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
FENCE_RE = re.compile(r"```.*?```", re.DOTALL)
EXTERNAL_RE = re.compile(r"^(?:[a-z][a-z0-9+.\-]*:|//|#)", re.IGNORECASE)


def tracked_files(root: Path) -> list[str]:
    out = subprocess.check_output(["git", "ls-files", "-z"], cwd=root)
    names = [n for n in out.decode().split("\0") if n]
    return [n for n in names if (root / n).is_file()]


def load_blocked_terms(root: Path, env: dict[str, str] | None = None) -> list[str]:
    env = os.environ if env is None else env
    raw = env.get("SCA_BLOCKED_TERMS", "")
    terms = re.split(r"[,\n]", raw)
    local = root / ".blocked-terms"
    if local.is_file():
        terms += local.read_text(encoding="utf-8").splitlines()
    cleaned = []
    for t in terms:
        t = t.strip()
        if t and not t.startswith("#") and t.lower() not in (c.lower() for c in cleaned):
            cleaned.append(t)
    return cleaned


def read_text(path: Path) -> str | None:
    data = path.read_bytes()
    if b"\0" in data[:8192]:
        return None  # binary
    return data.decode("utf-8", errors="replace")


def check_terms(root: Path, files: list[str], terms: list[str]) -> list[str]:
    if not terms:
        return []
    # Whole words only, so a short code like "abc" does not match "abcde".
    pattern = re.compile("|".join(rf"(?<!\w){re.escape(t)}(?!\w)" for t in terms), re.IGNORECASE)
    problems = []
    for name in files:
        if name == ".blocked-terms":
            continue
        hits = {m.group(0) for m in pattern.finditer(name)}
        text = read_text(root / name)
        if text is not None:
            for lineno, line in enumerate(text.splitlines(), 1):
                for m in pattern.finditer(line):
                    # Never print the term itself: CI logs are public.
                    problems.append(f"{name}:{lineno}: blocked term (#{_term_index(terms, m.group(0))})")
        for hit in hits:
            problems.append(f"{name}: blocked term in file name (#{_term_index(terms, hit)})")
    return problems


def _term_index(terms: list[str], hit: str) -> int:
    for i, t in enumerate(terms, 1):
        if t.lower() == hit.lower():
            return i
    return 0


def check_data_files(files: list[str]) -> list[str]:
    problems = []
    for name in files:
        if Path(name).suffix.lower() in DATA_SUFFIXES and not name.startswith(DATA_ALLOWED_DIRS):
            problems.append(f"{name}: data file outside examples/ (use the synthetic generator instead)")
    return problems


def check_sizes(root: Path, files: list[str]) -> list[str]:
    problems = []
    for name in files:
        size = (root / name).stat().st_size
        if size > MAX_BYTES:
            problems.append(f"{name}: {size / 1024 / 1024:.1f} MB, over the 2 MB limit")
    return problems


def check_secrets(root: Path, files: list[str]) -> list[str]:
    problems = []
    for name in files:
        base = Path(name).name
        if base == ".env" or (base.startswith(".env.") and base != ".env.example"):
            problems.append(f"{name}: .env files must not be committed (ship .env.example)")
        text = read_text(root / name)
        if text is None:
            continue
        for label, pattern in SECRET_PATTERNS:
            if pattern.search(text):
                problems.append(f"{name}: looks like it contains a {label}")
    return problems


def check_links(root: Path, files: list[str]) -> list[str]:
    problems = []
    docs = [n for n in files if n == "README.md" or (n.startswith("docs/") and n.endswith(".md"))]
    docs += [n for n in files if n in ("CONTRIBUTING.md",)]
    for name in sorted(set(docs)):
        text = FENCE_RE.sub("", read_text(root / name) or "")
        for target in LINK_RE.findall(text):
            if EXTERNAL_RE.match(target):
                continue
            path = unquote(target.split("#", 1)[0])
            if not path:
                continue
            resolved = (root / name).parent / path
            if not resolved.exists():
                problems.append(f"{name}: broken link to {target}")
    return problems


def run(root: Path, env: dict[str, str] | None = None) -> tuple[list[str], list[str]]:
    files = tracked_files(root)
    terms = load_blocked_terms(root, env)
    notes = []
    if not terms:
        notes.append(
            "No blocked terms configured (SCA_BLOCKED_TERMS or .blocked-terms): "
            "the company-data term check was skipped."
        )
    problems = (
        check_terms(root, files, terms)
        + check_data_files(files)
        + check_sizes(root, files)
        + check_secrets(root, files)
        + check_links(root, files)
    )
    return problems, notes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=".", help="repository root (default: current folder)")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    problems, notes = run(root)
    for note in notes:
        print(f"note: {note}")
    if problems:
        print(f"{len(problems)} hygiene problem(s):")
        for p in problems:
            print(f"  - {p}")
        return 1
    print("Repository hygiene: all checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
