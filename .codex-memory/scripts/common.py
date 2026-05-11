"""Shared helpers for Codex memory hooks and Codex-native compile path.

This layer is stdlib-only so the hooks can run directly under ``python3``
without depending on the legacy Claude SDK environment.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

WINDOWS_JSON_BACKSLASH_FIX = re.compile(r'(?<!\\)\\(?!["\\/bfnrtu])')

INDEX_TEMPLATE = (
    "# Knowledge Base Index\n\n"
    "| Article | Summary | Compiled From | Updated |\n"
    "|---------|---------|---------------|---------|\n"
)
LOG_TEMPLATE = "# Build Log\n\n"


@dataclass(frozen=True)
class ProjectPaths:
    root: Path
    codex_memory_dir: Path
    state_dir: Path
    prompts_dir: Path
    compile_runs_dir: Path
    compile_status_file: Path
    debug_log: Path
    daily_dir: Path
    knowledge_dir: Path
    knowledge_concepts_dir: Path
    knowledge_connections_dir: Path
    knowledge_qa_dir: Path
    index_file: Path
    knowledge_log_file: Path
    agents_file: Path
    compile_script: Path
    compile_codex_script: Path


def find_repo_root(start: str | Path | None = None) -> Path:
    """Resolve the repository root even when Codex starts in a subdirectory."""
    candidates: list[Path] = []
    if start:
        candidates.append(Path(start).expanduser().resolve())
    candidates.append(Path(__file__).resolve())

    for candidate in candidates:
        current = candidate if candidate.is_dir() else candidate.parent
        for parent in [current, *current.parents]:
            if (parent / ".git").exists():
                return parent
            if (parent / "AGENTS.md").exists() and (parent / "scripts").exists():
                return parent

    raise FileNotFoundError("Could not resolve repository root from current location.")


def get_project_paths(start: str | Path | None = None) -> ProjectPaths:
    root_override = os.environ.get("CODEX_MEMORY_ROOT")
    root = (
        Path(root_override).expanduser().resolve()
        if root_override
        else find_repo_root(start)
    )
    codex_memory_dir = root / ".codex-memory"
    knowledge_dir = root / "knowledge"
    return ProjectPaths(
        root=root,
        codex_memory_dir=codex_memory_dir,
        state_dir=codex_memory_dir / "state",
        prompts_dir=codex_memory_dir / "state" / "prompts",
        compile_runs_dir=codex_memory_dir / "state" / "compile-runs",
        compile_status_file=codex_memory_dir / "state" / "compile_status.json",
        debug_log=codex_memory_dir / "debug.log",
        daily_dir=root / "daily",
        knowledge_dir=knowledge_dir,
        knowledge_concepts_dir=knowledge_dir / "concepts",
        knowledge_connections_dir=knowledge_dir / "connections",
        knowledge_qa_dir=knowledge_dir / "qa",
        index_file=knowledge_dir / "index.md",
        knowledge_log_file=knowledge_dir / "log.md",
        agents_file=root / "AGENTS.md",
        compile_script=root / "scripts" / "compile.py",
        compile_codex_script=root / "scripts" / "compile_codex.py",
    )


def ensure_runtime_dirs(paths: ProjectPaths) -> None:
    paths.codex_memory_dir.mkdir(parents=True, exist_ok=True)
    paths.state_dir.mkdir(parents=True, exist_ok=True)
    paths.prompts_dir.mkdir(parents=True, exist_ok=True)
    paths.compile_runs_dir.mkdir(parents=True, exist_ok=True)
    paths.daily_dir.mkdir(parents=True, exist_ok=True)


def ensure_knowledge_dirs(paths: ProjectPaths) -> None:
    paths.knowledge_dir.mkdir(parents=True, exist_ok=True)
    paths.knowledge_concepts_dir.mkdir(parents=True, exist_ok=True)
    paths.knowledge_connections_dir.mkdir(parents=True, exist_ok=True)
    paths.knowledge_qa_dir.mkdir(parents=True, exist_ok=True)


def bootstrap_knowledge_files(paths: ProjectPaths) -> None:
    ensure_knowledge_dirs(paths)
    if not paths.index_file.exists():
        atomic_write(paths.index_file, INDEX_TEMPLATE)
    if not paths.knowledge_log_file.exists():
        atomic_write(paths.knowledge_log_file, LOG_TEMPLATE)


def get_logger(paths: ProjectPaths, name: str) -> logging.Logger:
    ensure_runtime_dirs(paths)
    logger = logging.getLogger(f"codex_memory.{name}")
    if logger.handlers:
        return logger

    logger.setLevel(logging.INFO)
    handler = logging.FileHandler(paths.debug_log, encoding="utf-8")
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")
    )
    logger.addHandler(handler)
    logger.propagate = False
    return logger


def parse_hook_input(stdin_text: str) -> dict:
    raw = stdin_text.strip()
    if not raw:
        return {}

    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return json.loads(WINDOWS_JSON_BACKSLASH_FIX.sub(r"\\\\", raw))


@contextmanager
def file_lock(lock_path: Path, timeout: float = 5.0) -> Iterator[None]:
    """A tiny cross-platform lock using O_EXCL to avoid concurrent corruption."""
    start = time.time()
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            break
        except FileExistsError:
            if time.time() - start >= timeout:
                raise TimeoutError(f"Timed out waiting for lock: {lock_path}")
            time.sleep(0.05)

    try:
        yield
    finally:
        try:
            lock_path.unlink()
        except FileNotFoundError:
            pass


def atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, delete=False
    ) as temp_file:
        temp_file.write(content)
        temp_path = Path(temp_file.name)
    os.replace(temp_path, path)


def read_text(path: Path, default: str = "") -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return default


def _now_local() -> datetime:
    return datetime.now(timezone.utc).astimezone()


def _now_iso() -> str:
    return _now_local().isoformat(timespec="seconds")


def build_daily_header(for_date: datetime) -> str:
    date_str = for_date.strftime("%Y-%m-%d")
    return (
        f"# Daily Log: {date_str}\n\n"
        "## Sessions\n\n"
        "## Memory Maintenance\n\n"
    )


def append_daily_entry(
    paths: ProjectPaths,
    session_id: str,
    entry_body: str,
    title: str = "Codex Session",
    captured_at: datetime | None = None,
) -> bool:
    """Append one session entry using lock + atomic replace.

    Returns ``True`` when a new entry was written and ``False`` when it was
    skipped as a duplicate.
    """
    ensure_runtime_dirs(paths)
    captured_at = captured_at or _now_local()
    daily_path = paths.daily_dir / f"{captured_at.strftime('%Y-%m-%d')}.md"
    marker = f"[session: {session_id}]"
    heading = f"### {title} ({captured_at.strftime('%H:%M')}) {marker}"
    lock_path = daily_path.with_suffix(".lock")

    with file_lock(lock_path):
        current = read_text(daily_path)
        if marker in current:
            return False
        if not current:
            current = build_daily_header(captured_at)
        if not current.endswith("\n"):
            current += "\n"
        updated = f"{current}{heading}\n\n{entry_body.strip()}\n\n"
        atomic_write(daily_path, updated)
    return True


def store_prompt_snapshot(paths: ProjectPaths, session_id: str, payload: dict) -> Path:
    ensure_runtime_dirs(paths)
    snapshot_path = paths.prompts_dir / f"{session_id}.json"
    atomic_write(snapshot_path, json.dumps(payload, ensure_ascii=False, indent=2))
    return snapshot_path


def load_prompt_snapshot(paths: ProjectPaths, session_id: str) -> dict | None:
    snapshot_path = paths.prompts_dir / f"{session_id}.json"
    if not snapshot_path.exists():
        return None
    try:
        return json.loads(snapshot_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def remove_prompt_snapshot(paths: ProjectPaths, session_id: str) -> None:
    snapshot_path = paths.prompts_dir / f"{session_id}.json"
    try:
        snapshot_path.unlink()
    except FileNotFoundError:
        pass


def tail_lines(path: Path, max_lines: int, max_chars: int) -> str:
    if not path.exists():
        return ""
    lines = path.read_text(encoding="utf-8").splitlines()
    excerpt = "\n".join(lines[-max_lines:])
    if len(excerpt) > max_chars:
        excerpt = excerpt[-max_chars:]
    return excerpt.strip()


def load_compile_status(paths: ProjectPaths) -> dict | None:
    try:
        return json.loads(paths.compile_status_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError):
        return None


def _status_relative_path(paths: ProjectPaths, path: Path | None) -> str | None:
    if path is None:
        return None
    try:
        return path.resolve().relative_to(paths.root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def new_compile_run(paths: ProjectPaths, run_id: str | None = None) -> tuple[str, Path, Path]:
    ensure_runtime_dirs(paths)
    run_id = run_id or f"{_now_local().strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:8]}"
    stdout_log = paths.compile_runs_dir / f"{run_id}.stdout.log"
    stderr_log = paths.compile_runs_dir / f"{run_id}.stderr.log"
    stdout_log.touch(exist_ok=True)
    stderr_log.touch(exist_ok=True)
    return run_id, stdout_log, stderr_log


def _build_status_payload(
    paths: ProjectPaths,
    *,
    status: str,
    compiler: str,
    command: list[str],
    daily_files: list[str],
    run_id: str,
    stdout_log: Path,
    stderr_log: Path,
    started_at: str,
    finished_at: str | None,
    exit_code: int | None,
    error_summary: str | None,
) -> dict:
    previous = load_compile_status(paths) or {}
    duration_seconds = None
    if finished_at:
        try:
            duration_seconds = round(
                (
                    datetime.fromisoformat(finished_at)
                    - datetime.fromisoformat(started_at)
                ).total_seconds(),
                3,
            )
        except ValueError:
            duration_seconds = None

    last_success_at = previous.get("last_success_at")
    last_success_files = previous.get("last_success_files", [])
    if status == "success":
        last_success_at = finished_at
        last_success_files = list(daily_files)

    last_failure_at = previous.get("last_failure_at")
    if status in {"failed", "unavailable"}:
        last_failure_at = finished_at

    return {
        "status": status,
        "compiler": compiler,
        "run_id": run_id,
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_seconds": duration_seconds,
        "daily_files": list(daily_files),
        "command": list(command),
        "exit_code": exit_code,
        "stdout_log": _status_relative_path(paths, stdout_log),
        "stderr_log": _status_relative_path(paths, stderr_log),
        "stdout_tail": tail_lines(stdout_log, max_lines=20, max_chars=4_000),
        "stderr_tail": tail_lines(stderr_log, max_lines=20, max_chars=4_000),
        "last_attempt_at": finished_at or started_at,
        "last_success_at": last_success_at,
        "last_failure_at": last_failure_at,
        "last_success_files": last_success_files,
        "error_summary": error_summary,
    }


def _write_compile_status(paths: ProjectPaths, payload: dict) -> None:
    ensure_runtime_dirs(paths)
    lock_path = paths.compile_status_file.with_suffix(".lock")
    with file_lock(lock_path):
        atomic_write(
            paths.compile_status_file,
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        )


def record_compile_started(
    paths: ProjectPaths,
    compiler: str,
    command: list[str],
    daily_files: list[str],
    run_id: str | None = None,
    stdout_log: Path | None = None,
    stderr_log: Path | None = None,
) -> dict:
    run_id, default_stdout_log, default_stderr_log = new_compile_run(paths, run_id)
    stdout_log = stdout_log or default_stdout_log
    stderr_log = stderr_log or default_stderr_log
    started_at = _now_iso()
    payload = _build_status_payload(
        paths,
        status="running",
        compiler=compiler,
        command=command,
        daily_files=daily_files,
        run_id=run_id,
        stdout_log=stdout_log,
        stderr_log=stderr_log,
        started_at=started_at,
        finished_at=None,
        exit_code=None,
        error_summary=None,
    )
    _write_compile_status(paths, payload)
    return payload


def record_compile_succeeded(
    paths: ProjectPaths,
    compiler: str,
    command: list[str],
    daily_files: list[str],
    run_id: str,
    stdout_log: Path,
    stderr_log: Path,
    exit_code: int = 0,
    status: str = "success",
) -> dict:
    previous = load_compile_status(paths) or {}
    started_at = previous.get("started_at") or _now_iso()
    finished_at = _now_iso()
    payload = _build_status_payload(
        paths,
        status=status,
        compiler=compiler,
        command=command,
        daily_files=daily_files,
        run_id=run_id,
        stdout_log=stdout_log,
        stderr_log=stderr_log,
        started_at=started_at,
        finished_at=finished_at,
        exit_code=exit_code,
        error_summary=None,
    )
    _write_compile_status(paths, payload)
    return payload


def record_compile_failed(
    paths: ProjectPaths,
    compiler: str,
    command: list[str],
    daily_files: list[str],
    run_id: str,
    stdout_log: Path,
    stderr_log: Path,
    exit_code: int | None,
    error_summary: str,
    status: str = "failed",
) -> dict:
    previous = load_compile_status(paths) or {}
    started_at = previous.get("started_at") or _now_iso()
    finished_at = _now_iso()
    payload = _build_status_payload(
        paths,
        status=status,
        compiler=compiler,
        command=command,
        daily_files=daily_files,
        run_id=run_id,
        stdout_log=stdout_log,
        stderr_log=stderr_log,
        started_at=started_at,
        finished_at=finished_at,
        exit_code=exit_code,
        error_summary=error_summary,
    )
    _write_compile_status(paths, payload)
    return payload


def _coerce_iso_datetime(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _recent_uncompiled_daily_files(paths: ProjectPaths, status: dict | None) -> list[str]:
    success_at = _coerce_iso_datetime((status or {}).get("last_success_at"))
    if success_at is None:
        return []

    recent: list[str] = []
    for daily_path in sorted(paths.daily_dir.glob("*.md")):
        modified_at = datetime.fromtimestamp(daily_path.stat().st_mtime, tz=timezone.utc).astimezone()
        if modified_at > success_at:
            recent.append(f"daily/{daily_path.name}")
    return recent


def build_session_context(
    paths: ProjectPaths,
    include_recent_daily: bool = True,
    max_chars: int = 18_000,
) -> str:
    parts: list[str] = []
    warnings: list[str] = []
    today = _now_local()
    parts.append(f"## Today\n{today.strftime('%Y-%m-%d %H:%M %Z')}")

    status = load_compile_status(paths)
    if not paths.index_file.exists():
        warnings.append("compiled memory is missing")
    if status is None:
        warnings.append("memory has never been successfully compiled")
    elif status.get("status") in {"failed", "unavailable"}:
        error_summary = status.get("error_summary")
        if error_summary:
            warnings.append(f"last compile failed: {error_summary}")
        else:
            warnings.append("last compile failed")

    recent_uncompiled = _recent_uncompiled_daily_files(paths, status)
    if recent_uncompiled:
        warnings.append(
            "recent uncompiled memory: " + ", ".join(Path(path).name for path in recent_uncompiled)
        )

    if warnings:
        parts.append("## Warnings\n" + "\n".join(f"- {item}" for item in warnings))

    index_content = read_text(paths.index_file, INDEX_TEMPLATE)
    parts.append(f"## Knowledge Base Index\n\n{index_content.strip()}")

    if include_recent_daily:
        recent_path: Path | None = None
        if recent_uncompiled:
            recent_path = paths.root / recent_uncompiled[-1]
        else:
            candidates = sorted(paths.daily_dir.glob("*.md"))
            if candidates:
                recent_path = candidates[-1]
        if recent_path and recent_path.exists():
            recent_excerpt = tail_lines(recent_path, max_lines=24, max_chars=2_500)
            if recent_excerpt:
                label = "## Recent Daily Log"
                if recent_uncompiled and recent_path.name in {Path(item).name for item in recent_uncompiled}:
                    label = "## Recent Daily Log (recent uncompiled memory)"
                parts.append(f"{label}\n\n{recent_excerpt}")

    context = "\n\n---\n\n".join(parts).strip()
    if len(context) > max_chars:
        context = context[:max_chars].rstrip() + "\n\n...(truncated)"
    return (
        "BEGIN GENERATED CODEX MEMORY CONTEXT\n"
        f"{context}\n"
        "END GENERATED CODEX MEMORY CONTEXT"
    )


def hooks_disabled() -> bool:
    return (
        os.environ.get("CODEX_MEMORY_INVOKED_BY") == "compile"
        or os.environ.get("CODEX_MEMORY_DISABLE_HOOKS") == "1"
    )


def hook_noop_payload(hook_event_name: str) -> dict:
    if hook_event_name == "SessionStart":
        return {
            "hookSpecificOutput": {
                "hookEventName": "SessionStart",
                "additionalContext": "",
            }
        }
    return {"continue": True}


def _choose_compile_target(paths: ProjectPaths, compiler_mode: str) -> tuple[str | None, Path | None, str | None]:
    mode = compiler_mode.lower().strip() or "codex"
    if mode == "none":
        return None, None, "compile skipped because CODEX_MEMORY_COMPILER=none"
    if mode == "claude":
        if paths.compile_script.exists():
            return "claude-sdk", paths.compile_script, None
        return None, None, "legacy Claude compiler is unavailable"

    if paths.compile_codex_script.exists():
        return "codex-cli", paths.compile_codex_script, None
    if paths.compile_script.exists():
        return "claude-sdk", paths.compile_script, None
    return None, None, "no compile script is available"


def _build_spawn_command(paths: ProjectPaths, script_path: Path, log_path: Path) -> list[str]:
    if shutil.which("uv"):
        return [
            "uv",
            "run",
            "--directory",
            str(paths.root),
            "python",
            str(script_path),
            "--file",
            str(log_path),
        ]
    return [sys.executable, str(script_path), "--file", str(log_path)]


def spawn_compile(paths: ProjectPaths, log_path: Path, logger: logging.Logger) -> bool:
    """Best-effort background compile for the just-updated daily log."""
    compiler_mode = os.environ.get("CODEX_MEMORY_COMPILER", "codex")
    compiler, script_path, unavailable_reason = _choose_compile_target(paths, compiler_mode)
    daily_files = [f"daily/{log_path.name}"]
    run_id, stdout_log, stderr_log = new_compile_run(paths)

    if compiler is None or script_path is None:
        record_compile_failed(
            paths=paths,
            compiler="codex-cli" if compiler_mode == "codex" else compiler_mode,
            command=[],
            daily_files=daily_files,
            run_id=run_id,
            stdout_log=stdout_log,
            stderr_log=stderr_log,
            exit_code=None,
            error_summary=unavailable_reason or "compile unavailable",
            status="unavailable",
        )
        logger.info("Skipping compile trigger: %s", unavailable_reason)
        return False

    cmd = _build_spawn_command(paths, script_path, log_path)
    record_compile_started(
        paths=paths,
        compiler=compiler,
        command=cmd,
        daily_files=daily_files,
        run_id=run_id,
        stdout_log=stdout_log,
        stderr_log=stderr_log,
    )

    env = os.environ.copy()
    env["CODEX_MEMORY_INVOKED_BY"] = "compile"
    env["CODEX_MEMORY_DISABLE_HOOKS"] = "1"
    env["CODEX_MEMORY_STATUS_RUN_ID"] = run_id
    env["CODEX_MEMORY_STATUS_STDOUT_LOG"] = str(stdout_log)
    env["CODEX_MEMORY_STATUS_STDERR_LOG"] = str(stderr_log)
    env["CODEX_MEMORY_STATUS_ALREADY_STARTED"] = "1"

    kwargs: dict[str, object] = {
        "cwd": str(paths.root),
        "env": env,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        kwargs["start_new_session"] = True

    try:
        with stdout_log.open("a", encoding="utf-8") as stdout_handle, stderr_log.open(
            "a", encoding="utf-8"
        ) as stderr_handle:
            subprocess.Popen(
                cmd,
                stdout=stdout_handle,
                stderr=stderr_handle,
                **kwargs,
            )
        logger.info("Spawned compile command for %s via %s", log_path.name, compiler)
        return True
    except Exception as exc:  # pragma: no cover - defensive
        record_compile_failed(
            paths=paths,
            compiler=compiler,
            command=cmd,
            daily_files=daily_files,
            run_id=run_id,
            stdout_log=stdout_log,
            stderr_log=stderr_log,
            exit_code=None,
            error_summary=str(exc),
            status="unavailable",
        )
        logger.error("Failed to spawn compile for %s: %s", log_path, exc)
        return False
