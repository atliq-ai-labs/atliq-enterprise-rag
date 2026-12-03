"""The repository reads like a product: it must not mention how it was made or for whom.

The words are built from fragments so that this file does not contain them itself."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def word(*parts: str) -> str:
    return "".join(parts)


FORBIDDEN = [
    word("train", "ing"),
    word("train", "ee"),
    word("cour", "se"),
    word("coh", "ort"),
    word("learn", "er"),
    word("instruct", "or"),
    word("simul", "ation"),
    word("simul", "ated"),
    word("boot", "camp"),
    word("custom", "er"),
    word("indus", "try"),
    word("PR", "D"),
    word("work", "shop"),
    word("curricu", "lum"),
    word("class", "room"),
    word("stud", "ent"),
]
PATTERN = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in FORBIDDEN) + r")s?\b", re.IGNORECASE)
SKIP_DIRS = {
    ".git",
    ".venv",
    "node_modules",
    ".data",
    "__pycache__",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
    "static",
    "wheels",
}
TEXT = {
    ".py",
    ".md",
    ".txt",
    ".yml",
    ".yaml",
    ".toml",
    ".json",
    ".html",
    ".css",
    ".js",
    ".sh",
    ".mako",
    ".ini",
    ".example",
    "",
}


def repository_files() -> list[Path]:
    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True)
    if tracked.returncode == 0 and tracked.stdout.strip():
        untracked = subprocess.run(
            ["git", "ls-files", "--others", "--exclude-standard"], cwd=ROOT, capture_output=True, text=True
        )
        names = [ROOT / line for line in [*tracked.stdout.splitlines(), *untracked.stdout.splitlines()]]
    else:  # pragma: no cover - not a git checkout
        names = [p for p in ROOT.rglob("*") if p.is_file()]
    return [
        p
        for p in names
        if p.is_file()
        and not (set(p.relative_to(ROOT).parts) & SKIP_DIRS)
        and p.suffix in TEXT
        and p.name != "uv.lock"
    ]


def test_nothing_mentions_who_or_what_the_repository_was_made_for() -> None:
    offenders: list[str] = []
    for path in repository_files():
        if path.relative_to(ROOT).parts[:2] == ("src", "atliq_rag") and "static" in path.parts:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for number, line in enumerate(text.splitlines(), start=1):
            if PATTERN.search(line):
                offenders.append(f"{path.relative_to(ROOT)}:{number}: {line.strip()[:100]}")
    assert offenders == [], "\n".join(offenders[:20])


def test_the_vendored_stylesheet_and_scripts_are_not_the_products_own_text() -> None:
    # vendored third-party files are checked for presence, not for wording
    for name in ("atliq-ui.css", "theme.js", "halftone.js"):
        assert (ROOT / "src" / "atliq_rag" / "ui" / "static" / "atliq-ui" / name).is_file()
        assert (ROOT / "vendor" / "atliq-ui-css" / name).is_file()
    assert (ROOT / "vendor" / "htmx" / "htmx.min.js").is_file()


def test_the_vendored_copies_match_each_other() -> None:
    for name in ("atliq-ui.css", "theme.js", "halftone.js"):
        a = (ROOT / "vendor" / "atliq-ui-css" / name).read_bytes()
        b = (ROOT / "src" / "atliq_rag" / "ui" / "static" / "atliq-ui" / name).read_bytes()
        assert a == b, f"run `make ui-assets`: {name} differs"


def test_only_the_fictional_brand_appears_in_the_examples() -> None:
    corpus = ROOT / "examples" / "corpus"
    names = sorted(p.name for p in corpus.iterdir())
    assert len(names) == 12
    for path in (ROOT / "examples").glob("*.json"):
        assert "Northwind" in path.read_text(encoding="utf-8") or path.name == "questions.json"


@pytest.mark.parametrize(
    "name",
    [
        "README.md",
        "CHANGELOG.md",
        "CONTRIBUTING.md",
        "LICENSE",
        "Makefile",
        "compose.yml",
        ".env.example",
        "Dockerfile",
        "pyproject.toml",
        "uv.lock",
    ],
)
def test_the_product_files_exist(name: str) -> None:
    assert (ROOT / name).is_file(), name


def test_the_documentation_set_is_complete() -> None:
    for name in ("overview", "concepts", "api", "mcp", "operations", "access-control", "known-limitations"):
        assert (ROOT / "docs" / f"{name}.md").is_file(), name
    text = (ROOT / "docs" / "known-limitations.md").read_text(encoding="utf-8")
    assert len(re.findall(r"^\d+\. \*\*", text, re.MULTILINE)) == 9
