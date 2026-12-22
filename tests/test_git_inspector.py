from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import backend.main as main
from backend.database import Database
from backend.desktop.git_inspector import GitInspectionError, GitInspector, _clean_text
from backend.desktop.service import DesktopService


def git(root: Path, *arguments: str, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "--no-optional-locks", *arguments],
        cwd=root,
        input=input_text,
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )


def initialize(root: Path) -> None:
    root.mkdir()
    git(root, "init", "-q")
    git(root, "config", "user.email", "git-inspector@example.invalid")
    git(root, "config", "user.name", "Git Inspector Test")


def commit_all(root: Path, subject: str) -> None:
    git(root, "add", "-A")
    git(root, "commit", "-qm", subject)


def tree_state(root: Path) -> dict[str, tuple[str, int]]:
    state = {}
    for path in root.rglob("*"):
        if path.is_file():
            stat = path.stat()
            state[str(path.relative_to(root))] = (
                hashlib.sha256(path.read_bytes()).hexdigest(),
                stat.st_mtime_ns,
            )
    return state


def helper_command(tmp_path: Path) -> tuple[str, Path]:
    marker = tmp_path / "helper-executed"
    script = tmp_path / "helper.py"
    script.write_text(
        "from pathlib import Path\n"
        "import sys\n"
        f"Path({str(marker)!r}).write_text('executed')\n"
        "sys.stdout.buffer.write(sys.stdin.buffer.read())\n"
    )
    return f'"{sys.executable}" "{script}"', marker


@pytest.mark.skipif(shutil.which("git") is None, reason="Git is not installed")
def test_git_inspection_is_metadata_only_and_does_not_execute_helpers_or_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "repo"
    initialize(root)
    (root / ".gitattributes").write_text("*.txt filter=foo\n")
    (root / "a.txt").write_text("one\n")
    commit_all(root, "initial subject")
    (root / "a.txt").write_text("one\ntwo trailing \n")
    (root / "b.txt").write_text("new\n")
    git(root, "add", "b.txt")
    (root / "c.txt").write_text("untracked\n")

    expected_branch = git(root, "branch", "--show-current").stdout.strip()
    command, marker = helper_command(tmp_path)
    git(root, "config", "filter.foo.clean", command)
    git(root, "config", "filter.foo.process", command)
    git(root, "config", "filter.foo.required", "true")
    git(root, "config", "core.fsmonitor", command)
    git(root, "config", "core.pager", command)
    git(root, "config", "diff.external", command)
    git(root, "config", "log.showSignature", "true")
    monkeypatch.setenv("GIT_EXTERNAL_DIFF", command)
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "not-the-repository"))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.pager")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", command)
    before = tree_state(root)
    real_popen = subprocess.Popen
    commands: list[tuple[tuple, dict]] = []

    def recording_popen(*args, **kwargs):
        commands.append((args, kwargs))
        return real_popen(*args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", recording_popen)
    report = GitInspector(root).inspect()

    assert commands
    for args, kwargs in commands:
        command_line = args[0]
        assert isinstance(command_line, list)
        assert kwargs["shell"] is False
        assert kwargs["cwd"] == root
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert command_line[1:3] == ["--no-optional-locks", "--no-pager"]
        assert not {"fetch", "pull", "push", "commit", "apply", "reset", "clean", "checkout", "add"} & set(command_line)
        assert all("helper.py" not in part for part in command_line)
        environment = kwargs["env"]
        assert "GIT_DIR" not in environment
        assert "GIT_EXTERNAL_DIFF" not in environment
        assert "GIT_CONFIG_COUNT" not in environment
        assert environment["GIT_CONFIG_GLOBAL"] == os.devnull
        assert environment["GIT_CONFIG_NOSYSTEM"] == "1"
        if "config" in command_line:
            assert "--get-regexp" in command_line
            assert "--includes" in command_line
    assert not marker.exists()
    assert tree_state(root) == before
    assert report["read_only"] is True
    assert report["filters_disabled"] == 1
    assert report["text_limit"] == 240
    assert report["has_commits"] is True
    assert report["detached"] is False
    assert report["branch"] == expected_branch
    assert report["branch"] in report["branches"]
    assert {(item["code"], item["path"]) for item in report["status"]} == {
        (" M", "a.txt"), ("A ", "b.txt"), ("??", "c.txt"),
    }
    assert {item["path"] for item in report["diff"]} == {"a.txt", "b.txt"}
    assert all(item["additions"] == 1 for item in report["diff"])
    assert report["diff_check"] == "issues_found"
    assert report["commits"][0]["subject"] == "initial subject"
    encoded = json.dumps(report)
    assert "two trailing" not in encoded
    assert str(root) not in encoded
    assert str(marker) not in encoded
    assert command not in encoded


@pytest.mark.skipif(shutil.which("git") is None, reason="Git is not installed")
def test_git_inspection_neutralizes_filters_from_included_config(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    initialize(root)
    command, marker = helper_command(tmp_path)
    included = tmp_path / "included.gitconfig"
    git(root, "config", "-f", str(included), "filter.included.clean", command)
    git(root, "config", "include.path", str(included))
    (root / ".gitattributes").write_text("*.txt filter=included\n")
    (root / "a.txt").write_text("one\n")
    commit_all(root, "included filter fixture")
    git(root, "config", "-f", str(included), "filter.included.process", command)
    git(root, "config", "-f", str(included), "filter.included.required", "true")
    (root / "a.txt").write_text("one\ntwo\n")
    marker.unlink(missing_ok=True)
    before = tree_state(root)

    report = GitInspector(root).inspect()

    assert not marker.exists()
    assert tree_state(root) == before
    assert report["filters_disabled"] == 1
    assert report["status"] == [{"code": " M", "path": "a.txt"}]


@pytest.mark.skipif(shutil.which("git") is None, reason="Git is not installed")
def test_git_inspection_ignores_global_helpers_and_escapes_repository_text(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "repo"
    initialize(root)
    command, marker = helper_command(tmp_path)
    global_config = tmp_path / "global.gitconfig"
    git(root, "config", "-f", str(global_config), "filter.global.clean", command)
    git(root, "config", "-f", str(global_config), "core.pager", command)
    (root / ".gitattributes").write_text("*.txt filter=global\n")
    (root / "a.txt").write_text("one\n")
    commit_all(root, "global filter fixture")
    (root / "a.txt").write_text("one\ntwo\n")
    odd_filename = "odd\tname.txt" if os.name != "nt" else "odd-name.txt"
    (root / odd_filename).write_text("odd\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(global_config))
    marker.unlink(missing_ok=True)

    report = GitInspector(root).inspect()

    assert not marker.exists()
    assert report["filters_disabled"] == 0
    expected_odd_path = r"odd\tname.txt" if os.name != "nt" else "odd-name.txt"
    assert {(item["code"], item["path"]) for item in report["status"]} == {
        (" M", "a.txt"), ("??", expected_odd_path),
    }


@pytest.mark.skipif(shutil.which("git") is None, reason="Git is not installed")
def test_git_inspection_distinguishes_a_plain_directory_from_missing_git(tmp_path: Path) -> None:
    with pytest.raises(GitInspectionError) as caught:
        GitInspector(tmp_path).inspect()
    assert caught.value.kind == "not_repository"
    assert caught.value.status_code == 409

    missing = GitInspector(tmp_path, executable="definitely-not-a-real-git-executable")
    assert missing.available() is False
    with pytest.raises(GitInspectionError) as unavailable:
        missing.inspect()
    assert unavailable.value.kind == "unavailable"
    assert unavailable.value.status_code == 503


def test_git_text_and_parser_failures_are_explicit_and_redacted(tmp_path: Path) -> None:
    assert _clean_text(b"tab\tline\nreturn\r") == r"tab\tline\nreturn\r"
    for value, kind in ((b"\xff", "invalid_output"), (b"x" * 241, "output_limit")):
        with pytest.raises(GitInspectionError) as caught:
            _clean_text(value)
        assert caught.value.kind == kind
        assert "xxx" not in str(caught.value)

    inspector = GitInspector(tmp_path)
    malformed_calls = (
        (inspector._status, ([],), b"bad\x00"),
        (inspector._status, ([],), b" M a.txt\x00\x00"),
        (inspector._status, ([],), b" M a.txt"),
        (inspector._diff, ("0" * 40, []), b"1\t0\x00"),
        (inspector._diff, ("0" * 40, []), b"1\t0\ta.txt"),
    )
    for method, arguments, output in malformed_calls:
        inspector._run = lambda *args, _output=output, **kwargs: (0, _output)  # type: ignore[method-assign]
        with pytest.raises(GitInspectionError) as caught:
            method(*arguments)
        assert caught.value.kind == "invalid_output"
        assert "private subject" not in str(caught.value)


def test_git_commit_parser_rejects_injected_or_mismatched_records(tmp_path: Path) -> None:
    inspector = GitInspector(tmp_path)
    head = "0" * 40

    def fake_run(arguments, **kwargs):
        if arguments[0] == "rev-list":
            return 0, f"{head}\n".encode()
        return 0, kwargs["record"]

    for record in (
        b"not-a-hash\tshort\tprivate subject\x00",
        f"{head}\t{head[:7]}\treal\x00".encode() + b"1" * 40 + b"\t1111111\tfake\x00",
        b"1" * 40 + b"\t1111111\tmismatched\x00",
        f"{head}\t{head[:7]}\tunterminated".encode(),
    ):
        inspector._run = lambda arguments, _record=record, **kwargs: fake_run(arguments, record=_record)  # type: ignore[method-assign]
        with pytest.raises(GitInspectionError) as caught:
            inspector._commits(head, [])
        assert caught.value.kind == "invalid_output"
        assert "private subject" not in str(caught.value)
        assert "fake" not in str(caught.value)


@pytest.mark.skipif(shutil.which("git") is None, reason="Git is not installed")
def test_git_inspection_preserves_hostile_commit_subject_as_one_escaped_field(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    initialize(root)
    (root / "a.txt").write_text("one\n")
    git(root, "add", "a.txt")
    git(root, "commit", "-q", "-F", "-", input_text="first\tsubject\rwith-cr\n\nbody\n")

    report = GitInspector(root).inspect()

    assert len(report["commits"]) == 1
    assert report["commits"][0]["subject"] == r"first\tsubject\rwith-cr"
    assert report["commits"][0]["id"] == git(root, "rev-parse", "HEAD").stdout.strip()


@pytest.mark.skipif(shutil.which("git") is None, reason="Git is not installed")
def test_git_inspection_caps_status_diff_branches_and_commit_subjects(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    initialize(root)
    for index in range(105):
        (root / f"tracked-{index:03d}.txt").write_text("initial\n")
    commit_all(root, "commit-0")
    for index in range(1, 7):
        git(root, "commit", "--allow-empty", "-qm", f"commit-{index}")
    for index in range(105):
        (root / f"tracked-{index:03d}.txt").write_text("initial\nchanged\n")
    for index in range(205):
        (root / f"untracked-{index:03d}.txt").write_text("new\n")
    head = git(root, "rev-parse", "HEAD").stdout.strip()
    git(
        root,
        "update-ref",
        "--stdin",
        input_text="".join(
            f"update refs/heads/bulk-{index:02d} {head}\n" for index in range(55)
        ),
    )

    report = GitInspector(root).inspect()

    assert report["status_total"] == 310
    assert len(report["status"]) == 200
    assert report["status_truncated"] is True
    assert report["diff_total"] == 105
    assert len(report["diff"]) == 100
    assert report["diff_truncated"] is True
    assert len(report["branches"]) == 50
    assert report["branches_truncated"] is True
    assert len(report["commits"]) == 5
    assert [item["subject"] for item in report["commits"]] == [
        "commit-6", "commit-5", "commit-4", "commit-3", "commit-2",
    ]


@pytest.mark.skipif(shutil.which("git") is None, reason="Git is not installed")
def test_git_inspection_handles_unborn_and_detached_heads(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    initialize(root)
    (root / "new.txt").write_text("new\n")

    unborn = GitInspector(root).inspect()
    assert unborn["has_commits"] is False
    assert unborn["head"] is None
    assert unborn["commits"] == []
    assert unborn["diff"] == []
    assert unborn["diff_check"] == "unavailable"
    assert unborn["detached"] is False
    assert unborn["status"] == [{"code": "??", "path": "new.txt"}]

    commit_all(root, "first commit")
    git(root, "checkout", "--detach", "-q")
    detached = GitInspector(root).inspect()
    assert detached["has_commits"] is True
    assert detached["detached"] is True
    assert detached["branch"] is None
    assert detached["commits"][0]["subject"] == "first commit"


def test_git_inspection_timeout_kills_the_child(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".git").mkdir()
    real_popen = subprocess.Popen

    def sleeping_popen(*args, **kwargs):
        return real_popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            **kwargs,
        )

    monkeypatch.setattr(subprocess, "Popen", sleeping_popen)
    inspector = GitInspector(tmp_path, timeout=0.05)
    started = time.monotonic()
    with pytest.raises(GitInspectionError) as caught:
        inspector.inspect()
    assert caught.value.kind == "timeout"
    assert time.monotonic() - started < 3


def test_git_inspection_output_caps_and_errors_do_not_leak_raw_details(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / ".git").mkdir()
    real_popen = subprocess.Popen

    def large_output_popen(*args, **kwargs):
        return real_popen(
            [sys.executable, "-c", "import sys; sys.stdout.write('x' * 100000)"],
            **kwargs,
        )

    monkeypatch.setattr(subprocess, "Popen", large_output_popen)
    with pytest.raises(GitInspectionError) as large:
        GitInspector(tmp_path, output_limit=64).inspect()
    assert large.value.kind == "output_limit"
    assert "xxxx" not in str(large.value)

    def failing_popen(*args, **kwargs):
        return real_popen(
            [
                sys.executable,
                "-c",
                "import sys; sys.stderr.write('private-raw-git-error'); sys.exit(7)",
            ],
            **kwargs,
        )

    monkeypatch.setattr(subprocess, "Popen", failing_popen)
    with pytest.raises(GitInspectionError) as failed:
        GitInspector(tmp_path).inspect()
    assert failed.value.kind == "not_repository"
    assert "private-raw-git-error" not in str(failed.value)

    with pytest.raises(ValueError):
        GitInspector(tmp_path, timeout=0)
    with pytest.raises(ValueError):
        GitInspector(tmp_path, output_limit=1)


class FakeGitInspector:
    def __init__(self) -> None:
        self.available_value = True
        self.calls = 0
        self.error: GitInspectionError | None = None

    def available(self) -> bool:
        return self.available_value

    def inspect(self) -> dict:
        self.calls += 1
        if not self.available_value:
            raise GitInspectionError("unavailable")
        if self.error:
            raise self.error
        return {"read_only": True, "note": "fake fixed-root report"}


def test_git_http_requires_typed_opt_in_and_revokes_unavailable_access(
    tmp_path: Path,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inspector = FakeGitInspector()
    database = Database(tmp_path / "desktop.db")
    service = DesktopService(database, git_inspector=inspector)  # type: ignore[arg-type]
    monkeypatch.setattr(main, "desktop", service)

    assert client.get("/api/desktop/git-inspection").status_code == 403
    assert inspector.calls == 0
    wrong = client.patch(
        "/api/desktop/features",
        json={"feature_id": "git-sentinel", "enabled": True, "confirmation": "wrong"},
    )
    assert wrong.status_code == 403
    enabled = client.patch(
        "/api/desktop/features",
        json={
            "feature_id": "git-sentinel",
            "enabled": True,
            "confirmation": "ENABLE GIT INSPECTION",
        },
    )
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["feature"]["status"] == "partial"
    assert enabled.json()["feature"]["controllable"] is True

    report = client.get("/api/desktop/git-inspection")
    assert report.status_code == 200
    assert report.json() == {"read_only": True, "note": "fake fixed-root report"}
    assert inspector.calls == 1
    assert client.post("/api/desktop/git-inspection").status_code == 405
    assert inspector.calls == 1

    for kind, status, detail in (
        ("timeout", 504, "exceeded its time limit"),
        ("not_repository", 409, "not the top level"),
        ("output_limit", 413, "exceeded the inspection limit"),
        ("invalid_output", 422, "unreadable response"),
    ):
        inspector.error = GitInspectionError(kind)
        failed = client.get("/api/desktop/git-inspection")
        assert failed.status_code == status
        assert detail in failed.json()["detail"]
    inspector.error = None

    disabled = client.patch(
        "/api/desktop/features",
        json={"feature_id": "git-sentinel", "enabled": False},
    )
    assert disabled.status_code == 200
    assert client.get("/api/desktop/git-inspection").status_code == 403

    client.patch(
        "/api/desktop/features",
        json={
            "feature_id": "git-sentinel",
            "enabled": True,
            "confirmation": "ENABLE GIT INSPECTION",
        },
    )
    inspector.available_value = False
    unavailable = client.get("/api/desktop/status").json()
    feature = next(item for item in unavailable["features"] if item["id"] == "git-sentinel")
    assert feature["enabled"] is False
    assert feature["controllable"] is False
    assert database.query_one(
        "SELECT enabled FROM desktop_features WHERE feature_id = 'git-sentinel'"
    )["enabled"] == 0

    # Availability returning does not silently restore the old authorization.
    inspector.available_value = True
    restored = client.get("/api/desktop/status").json()
    feature = next(item for item in restored["features"] if item["id"] == "git-sentinel")
    assert feature["enabled"] is False
    assert client.get("/api/desktop/git-inspection").status_code == 403


def test_git_http_runtime_loss_returns_503_and_persists_revocation(
    tmp_path: Path,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inspector = FakeGitInspector()
    database = Database(tmp_path / "desktop.db")
    service = DesktopService(database, git_inspector=inspector)  # type: ignore[arg-type]
    monkeypatch.setattr(main, "desktop", service)
    enabled = client.patch(
        "/api/desktop/features",
        json={
            "feature_id": "git-sentinel",
            "enabled": True,
            "confirmation": "ENABLE GIT INSPECTION",
        },
    )
    assert enabled.status_code == 200

    inspector.available_value = False
    unavailable = client.get("/api/desktop/git-inspection")
    assert unavailable.status_code == 503
    assert unavailable.json()["detail"] == "Git inspection is unavailable for the fixed repository root."
    assert inspector.calls == 1
    assert database.query_one(
        "SELECT enabled FROM desktop_features WHERE feature_id = 'git-sentinel'"
    )["enabled"] == 0

    inspector.available_value = True
    assert client.get("/api/desktop/git-inspection").status_code == 403
    assert inspector.calls == 1


def test_git_http_rechecks_consent_after_the_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    inspector = FakeGitInspector()
    service = DesktopService(Database(tmp_path / "desktop.db"), git_inspector=inspector)  # type: ignore[arg-type]
    service.set_enabled("git-sentinel", True, confirmation="ENABLE GIT INSPECTION")
    monkeypatch.setattr(main, "desktop", service)

    def revoke_during_read() -> dict:
        service.revoke_git_inspection()
        return {"read_only": True, "note": "must not be returned after opt-out"}

    inspector.inspect = revoke_during_read  # type: ignore[method-assign]
    with pytest.raises(HTTPException) as caught:
        asyncio.run(main.desktop_git_inspection())
    assert caught.value.status_code == 403
    assert "must not be returned" not in str(caught.value.detail)
