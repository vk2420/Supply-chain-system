"""Tests for scripts/repo_hygiene.py, run against throwaway git repos."""

import importlib.util
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "repo_hygiene.py"
spec = importlib.util.spec_from_file_location("repo_hygiene", SCRIPT)
hygiene = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hygiene)


def make_repo(tmp_path: Path, files: dict[str, str | bytes]) -> Path:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
    subprocess.run(["git", "add", "-f", "."], cwd=tmp_path, check=True)
    return tmp_path


def test_clean_repo_passes(tmp_path):
    root = make_repo(tmp_path, {
        "README.md": "See [docs](docs/a.md) and [web](https://example.com).\n",
        "docs/a.md": "# A\n",
        "examples/sample.csv": "a,b\n1,2\n",
    })
    problems, _ = hygiene.run(root, env={"SCA_BLOCKED_TERMS": "Acme Corp"})
    assert problems == []


def test_blocked_term_found_case_insensitive_without_printing_it(tmp_path):
    root = make_repo(tmp_path, {"notes.md": "Data from ACME CORP site\n"})
    problems, _ = hygiene.run(root, env={"SCA_BLOCKED_TERMS": "acme corp, other"})
    assert problems == ["notes.md:1: blocked term (#1)"]
    assert "acme" not in problems[0].lower()


def test_blocked_terms_from_local_file(tmp_path):
    root = make_repo(tmp_path, {"src/x.py": "SITE = 'DC-SECRET'\n"})
    (root / ".blocked-terms").write_text("# private list\ndc-secret\n", encoding="utf-8")
    problems, _ = hygiene.run(root, env={})
    assert problems == ["src/x.py:1: blocked term (#1)"]


def test_no_terms_configured_is_a_note_not_a_failure(tmp_path):
    root = make_repo(tmp_path, {"README.md": "hello\n"})
    problems, notes = hygiene.run(root, env={})
    assert problems == []
    assert notes and "skipped" in notes[0]


@pytest.mark.parametrize("name", ["data/export.csv", "site.db", "plan.xlsx"])
def test_data_files_outside_examples_fail(tmp_path, name):
    root = make_repo(tmp_path, {name: "x"})
    problems, _ = hygiene.run(root, env={})
    assert len(problems) == 1 and "data file" in problems[0]


def test_large_file_fails(tmp_path):
    root = make_repo(tmp_path, {"big.bin": b"\0" * (hygiene.MAX_BYTES + 1)})
    problems, _ = hygiene.run(root, env={})
    assert problems == ["big.bin: 2.0 MB, over the 2 MB limit"]


def test_env_file_and_key_shaped_string_fail(tmp_path):
    fake_key = "ghp_" + "a" * 36
    root = make_repo(tmp_path, {
        ".env": "X=1\n",
        ".env.example": "X=\n",
        "src/config.py": f"TOKEN = '{fake_key}'\n",
    })
    problems, _ = hygiene.run(root, env={})
    assert ".env: .env files must not be committed (ship .env.example)" in problems
    assert "src/config.py: looks like it contains a GitHub token" in problems
    assert len(problems) == 2


def test_broken_relative_link_fails_but_code_blocks_are_ignored(tmp_path):
    root = make_repo(tmp_path, {
        "README.md": "[gone](docs/missing.md)\n\n```\n[not a link](nowhere.md)\n```\n",
    })
    problems, _ = hygiene.run(root, env={})
    assert problems == ["README.md: broken link to docs/missing.md"]


def test_this_repository_is_clean():
    root = SCRIPT.parents[1]
    problems, _ = hygiene.run(root, env={})
    assert problems == []


def test_terms_match_whole_words_only(tmp_path):
    root = make_repo(tmp_path, {"a.md": "abcde words\nXYZ site\n"})
    problems, _ = hygiene.run(root, env={"SCA_BLOCKED_TERMS": "abc,xyz"})
    assert problems == ["a.md:2: blocked term (#2)"]
