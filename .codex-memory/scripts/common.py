"""Shared helpers for Codex memory hooks.

This layer is stdlib-only so the hooks can run directly under ``python3``
without depending on the Claude SDK environment.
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
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

WINDOWS_JSON_BACKSLASH_FIX = re.compile(r'(?<!\\)\\(?!["\\/bfnrtu])')


@dataclass(frozen=True)
class ProjectPaths:
    root: Path
    codex_memory_dir: Path
    state_dir: Path
    prompts_dir: Path
    debug_log: Path
    daily_dir: Path
    knowledge_dir: Path
    index_file: Path
    compile_script: Path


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
    return ProjectPaths(
        root=root,
        codex_memory_dir=codex_memory_dir,
        state_dir=codex_memory_dir / "state",
        prompts_dir=codex_memory_dir / "state" / "prompts",
        debug_log=codex_memory_dir / "debug.log",
        daily_dir=root / "daily",
        knowledge_dir=root / "knowledge",
        index_file=root / "knowledge" / "index.md",
        compile_script=root / "scripts" / "compile.py",
    )


def ensure_runtime_dirs(paths: ProjectPaths) -> None:
    paths.codex_memory_dir.mkdir(parents=True, exist_ok=True)
    paths.state_dir.mkdir(parents=True, exist_ok=True)
    paths.prompts_dir.mkdir(parents=True, exist_ok=True)
    paths.daily_dir.mkdir(parents=True, exist_ok=True)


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
    captured_at = captured_at or datetime.now(timezone.utc).astimezone()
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


def build_session_context(
    paths: ProjectPaths,
    include_recent_daily: bool = True,
    max_chars: int = 18_000,
) -> str:
    parts: list[str] = []
    today = datetime.now(timezone.utc).astimezone()
    parts.append(f"## Today\n{today.strftime('%Y-%m-%d %H:%M %Z')}")

    index_content = read_text(
        paths.index_file,
        "# Knowledge Base Index\n\n| Article | Summary | Compiled From | Updated |\n|---------|---------|---------------|---------|",
    )
    parts.append(f"## Knowledge Base Index\n\n{index_content.strip()}")

    if include_recent_daily:
        recent_path = paths.daily_dir / f"{today.strftime('%Y-%m-%d')}.md"
        if not recent_path.exists():
            yesterday = today.timestamp() - 86400
            recent_path = paths.daily_dir / (
                datetime.fromtimestamp(yesterday, tz=timezone.utc)
                .astimezone()
                .strftime("%Y-%m-%d")
                + ".md"
            )
        recent_excerpt = tail_lines(recent_path, max_lines=24, max_chars=2_500)
        if recent_excerpt:
            parts.append(f"## Recent Daily Log\n\n{recent_excerpt}")

    context = "\n\n---\n\n".join(parts).strip()
    if len(context) > max_chars:
        context = context[:max_chars].rstrip() + "\n\n...(truncated)"
    return context


def spawn_compile(paths: ProjectPaths, log_path: Path, logger: logging.Logger) -> bool:
    """Best-effort background compile for the just-updated daily log."""
    if not paths.compile_script.exists():
        logger.info("Skipping compile trigger; compile script missing.")
        return False

    if shutil.which("uv"):
        cmd = [
            "uv",
            "run",
            "--directory",
            str(paths.root),
            "python",
            str(paths.compile_script),
            "--file",
            str(log_path),
        ]
    else:
        cmd = [sys.executable, str(paths.compile_script), "--file", str(log_path)]

    kwargs: dict[str, object] = {
        "cwd": str(paths.root),
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        kwargs["start_new_session"] = True

    try:
        subprocess.Popen(cmd, **kwargs)
        logger.info("Spawned compile command for %s", log_path.name)
        return True
    except Exception as exc:  # pragma: no cover - defensive
        logger.error("Failed to spawn compile for %s: %s", log_path, exc)
        return False
