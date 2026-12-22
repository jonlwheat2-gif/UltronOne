"""Fixed-root, on-demand, read-only Git metadata inspection.

No repository path or command is accepted from the HTTP client. The inspector
never returns file contents, raw diffs, or raw Git errors. Repository-defined
filters, external diff/textconv, pagers, fsmonitor, and signature display are
disabled because even read-only Git commands can otherwise execute helpers.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any, Iterable

from ..database import utc_now

DEFAULT_REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
MAX_STATUS_ENTRIES = 200
MAX_DIFF_ENTRIES = 100
MAX_BRANCHES = 50
MAX_COMMITS = 5
MAX_FILTER_DRIVERS = 32
MAX_TEXT = 240

_ERROR_MESSAGES = {
    "unavailable": "Git inspection is unavailable for the fixed repository root.",
    "not_repository": "The fixed root is not the top level of a readable Git worktree.",
    "timeout": "Git inspection exceeded its time limit; no retry was attempted.",
    "output_limit": "Git output exceeded the inspection limit; no partial report was returned.",
    "invalid_output": "Git returned an unreadable response; no partial report was returned.",
    "failed": "Git could not complete the read-only inspection.",
}
_STATUS_CODES = {
    "unavailable": 503,
    "not_repository": 409,
    "timeout": 504,
    "output_limit": 413,
    "invalid_output": 422,
    "failed": 422,
}
_HASH = re.compile(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})")
_SHORT_HASH = re.compile(r"[0-9a-fA-F]{7,64}")


class GitInspectionError(RuntimeError):
    """A safe, client-displayable inspection failure with no raw Git detail."""

    def __init__(self, kind: str) -> None:
        if kind not in _ERROR_MESSAGES:
            raise ValueError(f"Unknown Git inspection error kind: {kind}")
        self.kind = kind
        self.status_code = _STATUS_CODES[kind]
        super().__init__(_ERROR_MESSAGES[kind])


def _error(kind: str) -> GitInspectionError:
    return GitInspectionError(kind)


def _clean_text(value: bytes, *, allow_empty: bool = False) -> str:
    try:
        text = value.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _error("invalid_output") from exc
    if len(text) > MAX_TEXT:
        raise _error("output_limit")
    escapes = {"\t": r"\t", "\n": r"\n", "\r": r"\r"}
    text = "".join(
        escapes.get(character, f"\\x{ord(character):02x}")
        if ord(character) < 32 or ord(character) == 127
        else character
        for character in text
    )
    if len(text) > MAX_TEXT:
        raise _error("output_limit")
    if not allow_empty and not text:
        raise _error("invalid_output")
    return text


def _ascii(value: bytes) -> str:
    try:
        return value.decode("ascii")
    except UnicodeDecodeError as exc:
        raise _error("invalid_output") from exc


def _nul_records(output: bytes) -> list[bytes]:
    if not output:
        return []
    if not output.endswith(b"\x00"):
        raise _error("invalid_output")
    records = output[:-1].split(b"\x00")
    if any(not record for record in records):
        raise _error("invalid_output")
    return records


class GitInspector:
    def __init__(
        self,
        root: str | Path | None = None,
        *,
        executable: str | None = None,
        timeout: float = 5.0,
        output_limit: int = 256 * 1024,
    ) -> None:
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 30:
            raise ValueError("timeout must be greater than zero and at most 30 seconds.")
        if (
            isinstance(output_limit, bool)
            or not isinstance(output_limit, int)
            or not 64 <= output_limit <= 4 * 1024 * 1024
        ):
            raise ValueError("output_limit must be between 64 bytes and 4 MiB.")
        self.root = Path(root) if root is not None else DEFAULT_REPOSITORY_ROOT
        self.root = self.root.expanduser().resolve()
        self.executable = executable
        self.timeout = float(timeout)
        self.output_limit = output_limit

    def _executable_path(self) -> str | None:
        return shutil.which(self.executable or "git")

    def available(self) -> bool:
        """Report runtime availability; inspect() separately validates the worktree."""
        try:
            return bool(self._executable_path() and self.root.is_dir())
        except OSError:
            return False

    def _environment(self) -> dict[str, str]:
        env = os.environ.copy()
        exact_removals = {
            "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
            "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE",
            "GIT_CEILING_DIRECTORIES", "GIT_DISCOVERY_ACROSS_FILESYSTEM", "GIT_CONFIG",
            "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_PARAMETERS",
            "GIT_CONFIG_COUNT", "GIT_CONFIG_NOSYSTEM", "GIT_EXTERNAL_DIFF", "GIT_DIFF_OPTS",
            "GIT_SSH", "GIT_SSH_COMMAND", "GIT_SSH_VARIANT", "GIT_PROXY_COMMAND",
            "GIT_ASKPASS", "SSH_ASKPASS", "GIT_PAGER_IN_USE", "GIT_FLUSH",
            "GIT_EXEC_PATH", "GIT_PREFIX", "GIT_TEMPLATE_DIR",
        }
        for key in list(env):
            if (
                key in exact_removals
                or key.startswith("GIT_CONFIG_KEY_")
                or key.startswith("GIT_CONFIG_VALUE_")
                or key.startswith("GIT_TRACE")
            ):
                env.pop(key, None)
        env.update({
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_PAGER": "cat",
            "PAGER": "cat",
            "GIT_ATTR_NOSYSTEM": "1",
            # Ignore user/system configuration, including global helpers. Local
            # and explicitly included config is still enumerated and neutralized.
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "LC_ALL": "C",
        })
        return env

    def _base_command(self, overrides: Iterable[str] = ()) -> list[str]:
        executable = self._executable_path()
        if not executable:
            raise _error("unavailable")
        return [
            executable,
            "--no-optional-locks",
            "--no-pager",
            "-c", "core.fsmonitor=false",
            "-c", "core.pager=cat",
            "-c", "pager.status=false",
            "-c", "pager.diff=false",
            "-c", "pager.log=false",
            "-c", "pager.branch=false",
            "-c", "pager.config=false",
            "-c", "log.showSignature=false",
            "-c", "i18n.logOutputEncoding=UTF-8",
            *overrides,
        ]

    @staticmethod
    def _kill(process: subprocess.Popen[bytes]) -> None:
        if process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass

    def _run(
        self,
        arguments: list[str],
        *,
        allowed: tuple[int, ...] = (0,),
        overrides: Iterable[str] = (),
        stdout_limit: int | None = None,
    ) -> tuple[int, bytes]:
        """Run one bounded command; stderr is counted but never returned."""
        command = [*self._base_command(overrides), *arguments]
        limit = self.output_limit if stdout_limit is None else stdout_limit
        if isinstance(limit, bool) or not isinstance(limit, int) or not 64 <= limit <= self.output_limit:
            raise ValueError("invalid stdout limit")
        try:
            process = subprocess.Popen(
                command,
                cwd=self.root,
                env=self._environment(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                shell=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as exc:
            raise _error("unavailable") from exc

        assert process.stdout is not None and process.stderr is not None
        streams = (process.stdout, process.stderr)
        stdout_chunks: list[bytes] = []
        exceeded = threading.Event()
        reader_failed = threading.Event()

        def read_stream(stream: Any, cap: int, chunks: list[bytes] | None) -> None:
            total = 0
            try:
                while True:
                    chunk = stream.read(16 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > cap:
                        exceeded.set()
                        self._kill(process)
                        return
                    if chunks is not None:
                        chunks.append(chunk)
            except (OSError, ValueError):
                reader_failed.set()
                self._kill(process)
            finally:
                try:
                    stream.close()
                except OSError:
                    pass

        threads = [
            threading.Thread(
                target=read_stream,
                args=(process.stdout, limit, stdout_chunks),
                daemon=True,
            ),
            threading.Thread(
                target=read_stream,
                args=(process.stderr, min(16 * 1024, limit), None),
                daemon=True,
            ),
        ]
        for thread in threads:
            thread.start()

        timed_out = False
        try:
            try:
                returncode = process.wait(timeout=self.timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                self._kill(process)
                try:
                    returncode = process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    returncode = -1
            for thread in threads:
                thread.join(timeout=1)
            if any(thread.is_alive() for thread in threads):
                self._kill(process)
                for stream in streams:
                    try:
                        stream.close()
                    except OSError:
                        pass
                for thread in threads:
                    thread.join(timeout=1)
        except Exception as exc:
            self._kill(process)
            raise _error("failed") from exc
        finally:
            self._kill(process)

        if timed_out:
            raise _error("timeout")
        if exceeded.is_set():
            raise _error("output_limit")
        if reader_failed.is_set() or any(thread.is_alive() for thread in threads):
            raise _error("failed")
        if returncode not in allowed:
            raise _error("failed")
        return returncode, b"".join(stdout_chunks)

    def _validated_root(self) -> None:
        try:
            _, output = self._run(
                ["rev-parse", "--show-toplevel"],
                stdout_limit=min(self.output_limit, 4096),
            )
        except GitInspectionError as exc:
            if exc.kind == "failed":
                raise _error("not_repository") from exc
            raise
        raw = output.rstrip(b"\r\n")
        if not raw or b"\n" in raw or b"\r" in raw or b"\x00" in raw:
            raise _error("invalid_output")
        try:
            actual = Path(os.fsdecode(raw)).resolve(strict=True)
        except OSError as exc:
            raise _error("not_repository") from exc
        if actual != self.root:
            raise _error("not_repository")

    def _filter_overrides(self) -> tuple[list[str], int]:
        # Read configured driver names only; this command does not execute them.
        # Empty clean/smudge/process values make Git pass content through instead
        # of invoking repository-defined commands during status or diff.
        _, output = self._run(
            ["config", "--includes", "--null", "--name-only", "--get-regexp", r"^filter\."],
            allowed=(0, 1),
            stdout_limit=min(self.output_limit, 64 * 1024),
        )
        drivers: set[str] = set()
        for raw in _nul_records(output):
            key = _ascii(raw)
            if not key.startswith("filter.") or len(key) > 200 or "." not in key[7:]:
                raise _error("invalid_output")
            driver = key[7:].rsplit(".", 1)[0]
            if not driver or len(driver) > 120:
                raise _error("invalid_output")
            drivers.add(driver)
        if len(drivers) > MAX_FILTER_DRIVERS:
            raise _error("output_limit")
        overrides: list[str] = []
        for driver in sorted(drivers):
            for suffix, value in (
                ("clean", ""), ("smudge", ""), ("process", ""), ("required", "false"),
            ):
                overrides.extend(["-c", f"filter.{driver}.{suffix}={value}"])
        return overrides, len(drivers)

    def _head(self, overrides: Iterable[str]) -> str | None:
        returncode, output = self._run(
            ["rev-parse", "--verify", "--quiet", "HEAD"],
            allowed=(0, 1),
            overrides=overrides,
            stdout_limit=min(self.output_limit, 128),
        )
        if returncode == 1:
            return None
        value = _ascii(output.strip())
        if not _HASH.fullmatch(value):
            raise _error("invalid_output")
        return value.lower()

    def _branch(self, overrides: Iterable[str]) -> str | None:
        _, output = self._run(
            ["branch", "--show-current"],
            overrides=overrides,
            stdout_limit=min(self.output_limit, 1024),
        )
        value = _clean_text(output.strip(), allow_empty=True)
        return value or None

    def _status(self, overrides: Iterable[str]) -> tuple[list[dict[str, str]], int, bool]:
        _, output = self._run(
            ["status", "--porcelain=v1", "-z", "--untracked-files=normal", "--no-renames"],
            overrides=overrides,
        )
        records = _nul_records(output)
        entries: list[dict[str, str]] = []
        for record in records[:MAX_STATUS_ENTRIES]:
            if len(record) < 4 or record[2:3] != b" ":
                raise _error("invalid_output")
            code = _ascii(record[:2])
            if any(character not in " MADRCUT?!" for character in code):
                raise _error("invalid_output")
            entries.append({"code": code, "path": _clean_text(record[3:])})
        return entries, len(records), len(records) > MAX_STATUS_ENTRIES

    def _diff(self, head: str, overrides: Iterable[str]) -> tuple[list[dict[str, Any]], int, bool]:
        _, output = self._run(
            [
                "diff", "--numstat", "-z", "--no-ext-diff", "--no-textconv",
                "--no-renames", head, "--",
            ],
            overrides=overrides,
        )
        records = _nul_records(output)
        entries: list[dict[str, Any]] = []
        for record in records[:MAX_DIFF_ENTRIES]:
            parts = record.split(b"\t", 2)
            if len(parts) != 3:
                raise _error("invalid_output")
            raw_additions, raw_deletions, raw_path = parts
            binary = raw_additions == b"-" and raw_deletions == b"-"
            if binary:
                additions = None
                deletions = None
            else:
                if (
                    not raw_additions.isdigit()
                    or not raw_deletions.isdigit()
                    or len(raw_additions) > 18
                    or len(raw_deletions) > 18
                ):
                    raise _error("invalid_output")
                additions = int(raw_additions)
                deletions = int(raw_deletions)
            entries.append({
                "additions": additions,
                "deletions": deletions,
                "binary": binary,
                "path": _clean_text(raw_path),
            })
        return entries, len(records), len(records) > MAX_DIFF_ENTRIES

    def _diff_check(self, head: str, overrides: Iterable[str]) -> str:
        # Output can contain source lines. It is deliberately discarded.
        returncode, _ = self._run(
            [
                "diff", "--check", "--no-ext-diff", "--no-textconv",
                "--no-renames", head, "--",
            ],
            allowed=(0, 2),
            overrides=overrides,
        )
        return "clean" if returncode == 0 else "issues_found"

    def _branches(self, overrides: Iterable[str]) -> tuple[list[str], bool]:
        _, output = self._run(
            [
                "for-each-ref", f"--count={MAX_BRANCHES + 1}", "--sort=refname",
                "--format=%(refname:short)", "refs/heads",
            ],
            overrides=overrides,
            stdout_limit=min(self.output_limit, 64 * 1024),
        )
        lines = output.splitlines()
        if any(not line for line in lines):
            raise _error("invalid_output")
        branches = [_clean_text(line) for line in lines[:MAX_BRANCHES]]
        return branches, len(lines) > MAX_BRANCHES

    def _commits(self, head: str, overrides: Iterable[str]) -> list[dict[str, str]]:
        # Cross-check records against an independent bounded ID list. A hostile
        # subject containing a delimiter therefore cannot inject a fake commit.
        _, expected_output = self._run(
            ["rev-list", f"--max-count={MAX_COMMITS}", head],
            overrides=overrides,
            stdout_limit=min(self.output_limit, 4096),
        )
        if not expected_output.endswith(b"\n"):
            raise _error("invalid_output")
        expected_ids = [_ascii(line).lower() for line in expected_output[:-1].split(b"\n")]
        if (
            not 1 <= len(expected_ids) <= MAX_COMMITS
            or any(not _HASH.fullmatch(value) for value in expected_ids)
        ):
            raise _error("invalid_output")

        _, output = self._run(
            [
                "log", f"-{MAX_COMMITS}", "-z", "--no-show-signature",
                "--format=%H%x09%h%x09%s", head, "--",
            ],
            overrides=overrides,
            stdout_limit=min(self.output_limit, 64 * 1024),
        )
        records = _nul_records(output)
        if len(records) != len(expected_ids):
            raise _error("invalid_output")
        commits: list[dict[str, str]] = []
        for record, expected_id in zip(records, expected_ids, strict=True):
            parts = record.split(b"\t", 2)
            if len(parts) != 3:
                raise _error("invalid_output")
            full_id = _ascii(parts[0]).lower()
            short_id = _ascii(parts[1]).lower()
            if (
                full_id != expected_id
                or not _HASH.fullmatch(full_id)
                or not _SHORT_HASH.fullmatch(short_id)
                or not full_id.startswith(short_id)
            ):
                raise _error("invalid_output")
            commits.append({
                "id": full_id,
                "short_id": short_id,
                "subject": _clean_text(parts[2], allow_empty=True),
            })
        return commits

    def inspect(self) -> dict[str, Any]:
        if not self.available():
            raise _error("unavailable")
        self._validated_root()
        overrides, filters_disabled = self._filter_overrides()
        head = self._head(overrides)
        branch = self._branch(overrides)
        status, status_total, status_truncated = self._status(overrides)
        branches, branches_truncated = self._branches(overrides)
        if head:
            diff, diff_total, diff_truncated = self._diff(head, overrides)
            diff_check = self._diff_check(head, overrides)
            commits = self._commits(head, overrides)
        else:
            diff, diff_total, diff_truncated = [], 0, False
            diff_check = "unavailable"
            commits = []
        return {
            "captured_at": utc_now(),
            "branch": branch,
            "detached": bool(head and not branch),
            "has_commits": head is not None,
            "head": head,
            "branches": branches,
            "branches_truncated": branches_truncated,
            "status": status,
            "status_total": status_total,
            "status_truncated": status_truncated,
            "diff": diff,
            "diff_total": diff_total,
            "diff_truncated": diff_truncated,
            "diff_check": diff_check,
            "commits": commits,
            "filters_disabled": filters_disabled,
            "text_limit": MAX_TEXT,
            "read_only": True,
            "note": f"Fixed-root, on-demand metadata only; separate commands are not an atomic snapshot. Global/system Git config is ignored; included local filter helpers are disabled, so filter-dependent status/diff statistics can differ. No fetch, mutation, file contents, raw diff, or raw error is returned. UTF-8 fields over {MAX_TEXT} characters or invalid UTF-8 fail explicitly; control characters are visibly escaped. Paths and commit subjects are untrusted and are not sent to a model by this panel.",
        }
