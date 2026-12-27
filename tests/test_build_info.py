import subprocess
from pathlib import Path

import pytest

from yudus_chat import __version__, build_info


@pytest.fixture(autouse=True)
def fresh():
    build_info.build.cache_clear()
    yield
    build_info.build.cache_clear()


def git(root: Path, *args: str) -> str:
    who = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    return subprocess.run(
        ["git", *who, *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


def test_counts_commits_and_marks_changes(tmp_path: Path) -> None:
    git(tmp_path, "init")
    assert build_info.from_git(tmp_path) is None  # no commit yet
    for text in ("one", "two"):
        (tmp_path / "a.txt").write_text(text)
        git(tmp_path, "add", ".")
        git(tmp_path, "commit", "-m", text)
    commit = git(tmp_path, "rev-parse", "--short=7", "HEAD")
    assert build_info.from_git(tmp_path) == f"2 ({commit})"
    (tmp_path / "a.txt").write_text("changed")
    assert build_info.from_git(tmp_path) == f"2 ({commit}, modified)"


def test_unknown_without_a_checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(build_info, "PACKAGE", tmp_path / "lib" / "yudus_chat")
    assert build_info.build() is None
    assert build_info.full_version() == __version__


def test_packaged_app_reads_the_saved_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(build_info, "PACKAGE", tmp_path)
    (tmp_path / build_info.SAVED).write_text("120 (b29714d)", "utf-8")
    assert build_info.full_version() == f"{__version__} build 120 (b29714d)"
