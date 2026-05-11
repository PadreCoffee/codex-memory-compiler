#!/usr/bin/env python3
"""Codex-native compiler skeleton.

The child ``codex exec`` process is read-only and returns structured JSON.
This Python wrapper validates the JSON, applies whitelisted knowledge writes
atomically, and records authoritative compile status.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
CODEX_MEMORY_SCRIPTS = REPO_ROOT / ".codex-memory" / "scripts"
if str(CODEX_MEMORY_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CODEX_MEMORY_SCRIPTS))

from common import (  # noqa: E402
    INDEX_TEMPLATE,
    LOG_TEMPLATE,
    atomic_write,
    bootstrap_knowledge_files,
    file_lock,
    get_project_paths,
    new_compile_run,
    read_text,
    record_compile_failed,
    record_compile_started,
    record_compile_succeeded,
)


def ensure_knowledge_bootstrap(paths) -> None:
    bootstrap_knowledge_files(paths)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Codex-native memory compiler skeleton")
    target_group = parser.add_mutually_exclusive_group(required=True)
    target_group.add_argument("--file", help="Compile a specific daily/YYYY-MM-DD.md file")
    target_group.add_argument("--all", action="store_true", help="Compile all daily logs")
    parser.add_argument("--dry-run", action="store_true", help="Show planned Codex compile without executing it")
    parser.add_argument("--no-apply", action="store_true", help="Validate Codex output but do not write files")
    parser.add_argument("--model", default=None, help="Model passed to codex exec")
    parser.add_argument("--reasoning-effort", default=None, help="Reasoning effort override for codex exec")
    parser.add_argument("--timeout", type=int, default=180, help="Wrapper timeout in seconds for codex exec")
    return parser.parse_args(argv)


def resolve_daily_file(paths, raw_path: str) -> Path:
    candidate = Path(raw_path).expanduser()
    if candidate.is_absolute():
        resolved = candidate.resolve()
    else:
        direct = (paths.root / candidate).resolve()
        daily_name = (paths.daily_dir / candidate.name).resolve()
        resolved = direct if direct.exists() else daily_name
    if not resolved.exists():
        raise FileNotFoundError(f"daily file not found: {raw_path}")
    if resolved.suffix != ".md":
        raise ValueError(f"daily file must be markdown: {raw_path}")
    resolved.relative_to(paths.daily_dir.resolve())
    return resolved


def select_daily_files(paths, args: argparse.Namespace) -> list[Path]:
    if args.file:
        return [resolve_daily_file(paths, args.file)]
    return sorted(paths.daily_dir.glob("*.md"))


def build_compile_prompt(paths, daily_files: list[Path]) -> str:
    agents_text = read_text(paths.agents_file)
    index_text = read_text(paths.index_file, INDEX_TEMPLATE)
    daily_sections = []
    for daily_path in daily_files:
        content = daily_path.read_text(encoding="utf-8")
        daily_sections.append(
            f"## {daily_path.relative_to(paths.root).as_posix()}\n```markdown\n{content}\n```"
        )

    return (
        "You are the Codex-native memory compiler.\n"
        "Return only JSON that matches the provided schema.\n"
        "Never emit shell commands. Never propose edits outside knowledge/.\n\n"
        "## Operating Contract\n"
        f"{agents_text}\n\n"
        "## Current Knowledge Index\n"
        f"{index_text}\n\n"
        "## Target Daily Logs\n"
        f"{'\n\n'.join(daily_sections)}\n\n"
        "## Task\n"
        "Produce structured operations that update only knowledge/index.md, knowledge/log.md, "
        "knowledge/concepts/*.md, knowledge/connections/*.md, and knowledge/qa/*.md.\n"
        "Prefer updating existing articles over duplicates. Keep the result factual and source-linked."
    )


def build_codex_command(
    *,
    codex_executable: str,
    prompt_path: Path,
    output_schema_path: Path,
    output_file_path: Path,
    repo_root: Path,
    model: str | None,
    reasoning_effort: str | None,
    timeout: int,
) -> list[str]:
    command = [
        codex_executable,
        "exec",
        "--sandbox",
        "read-only",
        "--ephemeral",
        "--disable",
        "codex_hooks",
        "-c",
        "features.codex_hooks=false",
        "-c",
        'approval_policy="never"',
        "--output-schema",
        str(output_schema_path),
        "--output-last-message",
        str(output_file_path),
        "--cd",
        str(repo_root),
    ]
    if model:
        command.extend(["--model", model])
    if reasoning_effort:
        command.extend(["-c", f'reasoning_effort="{reasoning_effort}"'])
    command.append("-")
    return command


def write_run_log(path: Path, text: str) -> None:
    if not text:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(text)
        if not text.endswith("\n"):
            handle.write("\n")


def emit(message: str, stdout_log: Path) -> None:
    print(message)
    write_run_log(stdout_log, message)


def _normalize_operation_path(paths, raw_path: str) -> Path:
    candidate = Path(raw_path)
    if candidate.is_absolute():
        raise ValueError(f"absolute paths are not allowed: {raw_path}")
    if ".." in candidate.parts:
        raise ValueError(f"path traversal is not allowed: {raw_path}")

    normalized = candidate.as_posix()
    allowed = (
        normalized in {"knowledge/index.md", "knowledge/log.md"}
        or normalized.startswith("knowledge/concepts/")
        or normalized.startswith("knowledge/connections/")
        or normalized.startswith("knowledge/qa/")
    )
    if not allowed:
        raise ValueError(f"path is outside allowed knowledge targets: {raw_path}")
    if not normalized.endswith(".md"):
        raise ValueError(f"only markdown knowledge files are allowed: {raw_path}")

    resolved = (paths.root / candidate).resolve()
    if not resolved.is_relative_to(paths.knowledge_dir.resolve()):
        raise ValueError(f"path escapes knowledge root: {raw_path}")
    return resolved


def validate_compile_result(result: dict, paths) -> list[dict]:
    required_list_fields = [
        "articles_created",
        "articles_updated",
        "connections_created",
        "warnings",
        "operations",
    ]
    if not isinstance(result, dict):
        raise ValueError("compile result must be a JSON object")
    if not isinstance(result.get("summary"), str):
        raise ValueError("compile result summary must be a string")
    for field in required_list_fields:
        if not isinstance(result.get(field), list):
            raise ValueError(f"compile result field must be a list: {field}")

    validated_operations: list[dict] = []
    for operation in result["operations"]:
        if not isinstance(operation, dict):
            raise ValueError("operation must be an object")
        op_type = operation.get("type")
        if op_type not in {"write_file", "append_file"}:
            raise ValueError(f"unsupported operation type: {op_type}")
        raw_path = operation.get("path")
        content = operation.get("content")
        reason = operation.get("reason")
        if not isinstance(raw_path, str) or not raw_path:
            raise ValueError("operation path must be a non-empty string")
        if not isinstance(content, str):
            raise ValueError("operation content must be a string")
        if reason is not None and not isinstance(reason, str):
            raise ValueError("operation reason must be a string when present")

        validated_operations.append(
            {
                "type": op_type,
                "path": raw_path,
                "content": content,
                "reason": reason,
                "resolved_path": _normalize_operation_path(paths, raw_path),
            }
        )

    return validated_operations


def apply_operations(paths, operations: list[dict]) -> None:
    ensure_knowledge_bootstrap(paths)
    for operation in operations:
        target_path = operation["resolved_path"]
        if operation["type"] == "write_file":
            atomic_write(target_path, operation["content"])
            continue

        lock_path = target_path.with_suffix(target_path.suffix + ".lock")
        with file_lock(lock_path):
            current = read_text(target_path)
            updated = current + operation["content"]
            atomic_write(target_path, updated)


def load_structured_result(result_file_path: Path) -> dict:
    if not result_file_path.exists():
        raise FileNotFoundError(f"Codex output file not found: {result_file_path}")
    try:
        return json.loads(result_file_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Codex output is not valid JSON: {exc}") from exc


def initialize_run(paths):
    run_id = os.environ.get("CODEX_MEMORY_STATUS_RUN_ID")
    stdout_log_raw = os.environ.get("CODEX_MEMORY_STATUS_STDOUT_LOG")
    stderr_log_raw = os.environ.get("CODEX_MEMORY_STATUS_STDERR_LOG")
    already_started = os.environ.get("CODEX_MEMORY_STATUS_ALREADY_STARTED") == "1"
    if run_id and stdout_log_raw and stderr_log_raw:
        stdout_log = Path(stdout_log_raw)
        stderr_log = Path(stderr_log_raw)
        stdout_log.parent.mkdir(parents=True, exist_ok=True)
        stderr_log.parent.mkdir(parents=True, exist_ok=True)
        stdout_log.touch(exist_ok=True)
        stderr_log.touch(exist_ok=True)
        return run_id, stdout_log, stderr_log, already_started
    run_id, stdout_log, stderr_log = new_compile_run(paths)
    return run_id, stdout_log, stderr_log, False


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    paths = get_project_paths(Path.cwd())
    ensure_knowledge_bootstrap(paths)
    daily_files = select_daily_files(paths, args)
    if not daily_files:
        print("No daily files selected.")
        return 0

    run_id, stdout_log, stderr_log, already_started = initialize_run(paths)
    output_schema_path = paths.root / "scripts" / "schemas" / "compile_result.schema.json"
    output_file_path = paths.compile_runs_dir / f"{run_id}.result.json"
    prompt_file_path = paths.compile_runs_dir / f"{run_id}.prompt.md"
    prompt_text = build_compile_prompt(paths, daily_files)
    atomic_write(prompt_file_path, prompt_text)
    codex_executable = os.environ.get("CODEX_EXECUTABLE", "codex")
    command = build_codex_command(
        codex_executable=codex_executable,
        prompt_path=prompt_file_path,
        output_schema_path=output_schema_path,
        output_file_path=output_file_path,
        repo_root=paths.root,
        model=args.model,
        reasoning_effort=args.reasoning_effort,
        timeout=args.timeout,
    )
    daily_rel_paths = [daily.relative_to(paths.root).as_posix() for daily in daily_files]

    if not already_started:
        record_compile_started(
            paths=paths,
            compiler="codex-cli",
            command=command,
            daily_files=daily_rel_paths,
            run_id=run_id,
            stdout_log=stdout_log,
            stderr_log=stderr_log,
        )

    if args.dry_run:
        emit(f"[DRY RUN] Daily files: {', '.join(daily_rel_paths)}", stdout_log)
        emit(f"[DRY RUN] Command: {' '.join(command)}", stdout_log)
        emit(f"[DRY RUN] Prompt file: {prompt_file_path}", stdout_log)
        emit(f"[DRY RUN] Output schema: {output_schema_path}", stdout_log)
        emit(f"[DRY RUN] Output file: {output_file_path}", stdout_log)
        emit(f"[DRY RUN] Status file: {paths.compile_status_file}", stdout_log)
        record_compile_succeeded(
            paths=paths,
            compiler="codex-cli",
            command=command,
            daily_files=daily_rel_paths,
            run_id=run_id,
            stdout_log=stdout_log,
            stderr_log=stderr_log,
            exit_code=0,
            status="dry_run",
        )
        return 0

    env = os.environ.copy()
    env["CODEX_MEMORY_INVOKED_BY"] = "compile"
    env["CODEX_MEMORY_DISABLE_HOOKS"] = "1"

    try:
        completed = subprocess.run(
            command,
            input=prompt_text,
            text=True,
            capture_output=True,
            cwd=paths.root,
            env=env,
            timeout=args.timeout,
        )
    except subprocess.TimeoutExpired as exc:
        write_run_log(stderr_log, f"Timed out after {args.timeout}s")
        record_compile_failed(
            paths=paths,
            compiler="codex-cli",
            command=command,
            daily_files=daily_rel_paths,
            run_id=run_id,
            stdout_log=stdout_log,
            stderr_log=stderr_log,
            exit_code=None,
            error_summary=f"codex exec timed out after {args.timeout}s",
        )
        print(f"Compile failed: {exc}", file=sys.stderr)
        return 1

    write_run_log(stdout_log, completed.stdout)
    write_run_log(stderr_log, completed.stderr)
    if completed.returncode != 0:
        summary = f"codex exec exited with code {completed.returncode}"
        record_compile_failed(
            paths=paths,
            compiler="codex-cli",
            command=command,
            daily_files=daily_rel_paths,
            run_id=run_id,
            stdout_log=stdout_log,
            stderr_log=stderr_log,
            exit_code=completed.returncode,
            error_summary=summary,
        )
        print(summary, file=sys.stderr)
        return completed.returncode or 1

    try:
        result = load_structured_result(output_file_path)
        validated_operations = validate_compile_result(result, paths)
        if not args.no_apply:
            apply_operations(paths, validated_operations)
    except Exception as exc:
        record_compile_failed(
            paths=paths,
            compiler="codex-cli",
            command=command,
            daily_files=daily_rel_paths,
            run_id=run_id,
            stdout_log=stdout_log,
            stderr_log=stderr_log,
            exit_code=completed.returncode,
            error_summary=str(exc),
        )
        print(f"Compile failed: {exc}", file=sys.stderr)
        return 1

    record_compile_succeeded(
        paths=paths,
        compiler="codex-cli",
        command=command,
        daily_files=daily_rel_paths,
        run_id=run_id,
        stdout_log=stdout_log,
        stderr_log=stderr_log,
        exit_code=completed.returncode,
        status="success",
    )
    print(f"Compile succeeded for {', '.join(daily_rel_paths)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
