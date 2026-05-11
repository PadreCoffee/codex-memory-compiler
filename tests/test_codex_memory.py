from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / ".codex-memory" / "scripts"
HOOKS_DIR = REPO_ROOT / ".codex-memory" / "hooks"


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class CodexMemoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.common = load_module("common", SCRIPTS_DIR / "common.py")
        cls.transcript = load_module("transcript", SCRIPTS_DIR / "transcript.py")
        cls.summarizer = load_module("summarizer", SCRIPTS_DIR / "summarizer.py")

    def make_repo(self) -> Path:
        temp_root = Path(tempfile.mkdtemp(prefix="codex-memory-test-"))
        (temp_root / ".git").mkdir()
        (temp_root / "scripts").mkdir()
        (temp_root / "daily").mkdir()
        (temp_root / "knowledge").mkdir()
        (temp_root / "AGENTS.md").write_text("# test\n", encoding="utf-8")
        (temp_root / "knowledge" / "index.md").write_text(
            "# Knowledge Base Index\n\n| Article | Summary | Compiled From | Updated |\n",
            encoding="utf-8",
        )
        return temp_root

    def write_compile_status(self, repo: Path, payload: dict) -> Path:
        status_dir = repo / ".codex-memory" / "state"
        status_dir.mkdir(parents=True, exist_ok=True)
        status_path = status_dir / "compile_status.json"
        status_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return status_path

    def load_compile_codex(self):
        return load_module("compile_codex", REPO_ROOT / "scripts" / "compile_codex.py")

    def test_append_daily_entry_is_atomic_and_deduplicated(self):
        repo = self.make_repo()
        paths = self.common.get_project_paths(repo)

        wrote = self.common.append_daily_entry(
            paths=paths,
            session_id="session-123",
            entry_body="**Context:** Implemented memory hook.\n",
        )
        skipped = self.common.append_daily_entry(
            paths=paths,
            session_id="session-123",
            entry_body="should not be written",
        )

        self.assertTrue(wrote)
        self.assertFalse(skipped)
        daily_files = list((repo / "daily").glob("*.md"))
        self.assertEqual(len(daily_files), 1)
        content = daily_files[0].read_text(encoding="utf-8")
        self.assertIn("[session: session-123]", content)
        self.assertEqual(content.count("[session: session-123]"), 1)

    def test_transcript_parser_supports_codex_payload_shape(self):
        repo = self.make_repo()
        transcript_path = repo / "transcript.jsonl"
        transcript_path.write_text(
            "\n".join(
                [
                    json.dumps(
                        {
                            "timestamp": "2026-05-11T10:00:00Z",
                            "type": "response_item",
                            "payload": {
                                "type": "message",
                                "role": "user",
                                "content": [{"type": "input_text", "text": "Use `uv run python scripts/compile.py`"}],
                            },
                        }
                    ),
                    json.dumps(
                        {
                            "timestamp": "2026-05-11T10:01:00Z",
                            "type": "response_item",
                            "payload": {
                                "type": "message",
                                "role": "assistant",
                                "content": [{"type": "output_text", "text": "We should keep the existing compiler."}],
                            },
                        }
                    ),
                ]
            ),
            encoding="utf-8",
        )

        messages = self.transcript.load_messages(transcript_path)
        self.assertEqual(len(messages), 2)
        self.assertEqual(messages[0].role, "user")
        self.assertIn("compile.py", messages[0].text)

    def test_summarizer_redacts_secrets_and_collects_commands(self):
        messages = [
            self.transcript.Message(
                role="user",
                text="Please use `uv run python scripts/compile.py` and token=supersecretvalue",
            ),
            self.transcript.Message(
                role="assistant",
                text="We should keep the existing compiler and avoid changing Claude support.",
            ),
        ]

        entry = self.summarizer.build_daily_entry(
            messages=messages,
            session_id="abc",
            model="codex-mini-latest",
            cwd="/tmp/project",
        )

        self.assertIn("Useful command", entry)
        self.assertIn("[REDACTED]", entry)
        self.assertIn("keep the existing compiler", entry)

    def test_generated_memory_blocks_are_stripped(self):
        text = (
            "Before\n"
            "BEGIN GENERATED CODEX MEMORY CONTEXT\n"
            "Injected memory that must not be re-ingested.\n"
            "END GENERATED CODEX MEMORY CONTEXT\n"
            "After"
        )

        stripped = self.transcript.strip_generated_memory_blocks(text)
        sanitized = self.summarizer.sanitize_text(text)

        self.assertEqual(stripped, "Before\nAfter")
        self.assertNotIn("Injected memory", sanitized)

    def test_session_start_hook_returns_additional_context(self):
        repo = self.make_repo()
        hook = HOOKS_DIR / "session_start.py"
        result = subprocess.run(
            [sys.executable, str(hook)],
            input=json.dumps({"cwd": str(repo), "hook_event_name": "SessionStart"}),
            text=True,
            capture_output=True,
            check=True,
        )
        payload = json.loads(result.stdout)
        self.assertEqual(payload["hookSpecificOutput"]["hookEventName"], "SessionStart")
        self.assertIn("Knowledge Base Index", payload["hookSpecificOutput"]["additionalContext"])
        self.assertIn("BEGIN GENERATED CODEX MEMORY CONTEXT", payload["hookSpecificOutput"]["additionalContext"])
        self.assertIn("END GENERATED CODEX MEMORY CONTEXT", payload["hookSpecificOutput"]["additionalContext"])

    def test_session_start_hook_guard_returns_noop(self):
        repo = self.make_repo()
        hook = HOOKS_DIR / "session_start.py"
        env = os.environ.copy()
        env["CODEX_MEMORY_INVOKED_BY"] = "compile"
        env["CODEX_MEMORY_DISABLE_HOOKS"] = "1"
        result = subprocess.run(
            [sys.executable, str(hook)],
            input=json.dumps({"cwd": str(repo), "hook_event_name": "SessionStart"}),
            text=True,
            capture_output=True,
            check=True,
            env=env,
        )

        payload = json.loads(result.stdout)
        self.assertEqual(payload["hookSpecificOutput"]["additionalContext"], "")

    def test_user_prompt_submit_hook_guard_returns_noop(self):
        repo = self.make_repo()
        hook = HOOKS_DIR / "user_prompt_submit.py"
        env = os.environ.copy()
        env["CODEX_MEMORY_DISABLE_HOOKS"] = "1"
        result = subprocess.run(
            [sys.executable, str(hook)],
            input=json.dumps(
                {
                    "cwd": str(repo),
                    "session_id": "guard-001",
                    "turn_id": "turn-1",
                    "prompt": "should not persist",
                }
            ),
            text=True,
            capture_output=True,
            check=True,
            env=env,
        )

        payload = json.loads(result.stdout)
        self.assertTrue(payload["continue"])
        self.assertFalse((repo / ".codex-memory" / "state" / "prompts" / "guard-001.json").exists())

    def test_stop_hook_guard_returns_noop_without_daily_write(self):
        repo = self.make_repo()
        hook = HOOKS_DIR / "stop.py"
        env = os.environ.copy()
        env["CODEX_MEMORY_INVOKED_BY"] = "compile"
        result = subprocess.run(
            [sys.executable, str(hook)],
            input=json.dumps(
                {
                    "cwd": str(repo),
                    "session_id": "guard-stop",
                    "hook_event_name": "Stop",
                    "last_assistant_message": "should be ignored",
                }
            ),
            text=True,
            capture_output=True,
            check=True,
            env=env,
        )

        payload = json.loads(result.stdout)
        self.assertTrue(payload["continue"])
        daily_files = list((repo / "daily").glob("*.md"))
        self.assertEqual(daily_files, [])

    def test_session_start_warns_when_index_missing_and_status_missing(self):
        repo = self.make_repo()
        (repo / "knowledge" / "index.md").unlink()
        hook = HOOKS_DIR / "session_start.py"
        result = subprocess.run(
            [sys.executable, str(hook)],
            input=json.dumps({"cwd": str(repo), "hook_event_name": "SessionStart"}),
            text=True,
            capture_output=True,
            check=True,
        )

        context = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("compiled memory is missing", context)
        self.assertIn("memory has never been successfully compiled", context)

    def test_session_start_warns_when_last_compile_failed(self):
        repo = self.make_repo()
        self.write_compile_status(
            repo,
            {
                "status": "failed",
                "compiler": "codex-cli",
                "started_at": "2026-05-11T10:00:00+00:00",
                "finished_at": "2026-05-11T10:01:00+00:00",
                "duration_seconds": 60.0,
                "daily_files": ["daily/2026-05-11.md"],
                "command": ["codex", "exec"],
                "exit_code": 1,
                "stdout_log": ".codex-memory/state/compile-runs/run.stdout.log",
                "stderr_log": ".codex-memory/state/compile-runs/run.stderr.log",
                "stdout_tail": "",
                "stderr_tail": "boom",
                "last_attempt_at": "2026-05-11T10:01:00+00:00",
                "last_success_at": None,
                "last_failure_at": "2026-05-11T10:01:00+00:00",
                "last_success_files": [],
                "error_summary": "structured result validation failed",
            },
        )

        hook = HOOKS_DIR / "session_start.py"
        result = subprocess.run(
            [sys.executable, str(hook)],
            input=json.dumps({"cwd": str(repo), "hook_event_name": "SessionStart"}),
            text=True,
            capture_output=True,
            check=True,
        )

        context = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("last compile failed", context)
        self.assertIn("structured result validation failed", context)

    def test_session_start_labels_recent_uncompiled_memory(self):
        repo = self.make_repo()
        recent_daily = repo / "daily" / "2026-05-11.md"
        recent_daily.write_text("# Daily Log: 2026-05-11\n", encoding="utf-8")
        old_success = datetime.now(timezone.utc) - timedelta(days=7)
        self.write_compile_status(
            repo,
            {
                "status": "success",
                "compiler": "codex-cli",
                "started_at": old_success.isoformat(),
                "finished_at": old_success.isoformat(),
                "duration_seconds": 1.0,
                "daily_files": ["daily/2026-05-01.md"],
                "command": ["codex", "exec"],
                "exit_code": 0,
                "stdout_log": ".codex-memory/state/compile-runs/run.stdout.log",
                "stderr_log": ".codex-memory/state/compile-runs/run.stderr.log",
                "stdout_tail": "",
                "stderr_tail": "",
                "last_attempt_at": old_success.isoformat(),
                "last_success_at": old_success.isoformat(),
                "last_failure_at": None,
                "last_success_files": ["daily/2026-05-01.md"],
                "error_summary": None,
            },
        )
        os.utime(recent_daily, None)

        hook = HOOKS_DIR / "session_start.py"
        result = subprocess.run(
            [sys.executable, str(hook)],
            input=json.dumps({"cwd": str(repo), "hook_event_name": "SessionStart"}),
            text=True,
            capture_output=True,
            check=True,
        )

        context = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("recent uncompiled memory", context)
        self.assertIn("2026-05-11.md", context)

    def test_stop_hook_writes_daily_log(self):
        repo = self.make_repo()
        (repo / "scripts" / "compile.py").write_text("print('noop')\n", encoding="utf-8")
        transcript_path = repo / "transcript.jsonl"
        transcript_path.write_text(
            json.dumps(
                {
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": "Fix the query behavior and keep Claude support."}],
                    }
                }
            )
            + "\n",
            encoding="utf-8",
        )

        hook = HOOKS_DIR / "stop.py"
        result = subprocess.run(
            [sys.executable, str(hook)],
            input=json.dumps(
                {
                    "cwd": str(repo),
                    "session_id": "stop-001",
                    "hook_event_name": "Stop",
                    "transcript_path": str(transcript_path),
                    "model": "codex-mini-latest",
                    "last_assistant_message": "We should keep the existing compiler.",
                }
            ),
            text=True,
            capture_output=True,
            check=True,
        )

        payload = json.loads(result.stdout)
        self.assertTrue(payload["continue"])
        daily_files = list((repo / "daily").glob("*.md"))
        self.assertEqual(len(daily_files), 1)
        content = daily_files[0].read_text(encoding="utf-8")
        self.assertIn("stop-001", content)
        self.assertIn("keep the existing compiler", content)

    def test_compile_status_lifecycle_and_atomic_write(self):
        repo = self.make_repo()
        paths = self.common.get_project_paths(repo)
        stdout_log = paths.state_dir / "compile-runs" / "run.stdout.log"
        stderr_log = paths.state_dir / "compile-runs" / "run.stderr.log"

        self.common.record_compile_started(
            paths=paths,
            compiler="codex-cli",
            command=["codex", "exec", "--ephemeral"],
            daily_files=["daily/2026-05-11.md"],
            run_id="run",
            stdout_log=stdout_log,
            stderr_log=stderr_log,
        )
        started = self.common.load_compile_status(paths)
        self.assertEqual(started["status"], "running")
        self.assertTrue(stdout_log.exists())
        self.assertTrue(stderr_log.exists())

        stdout_log.write_text("line1\nline2\n", encoding="utf-8")
        stderr_log.write_text("warn1\n", encoding="utf-8")
        self.common.record_compile_succeeded(
            paths=paths,
            compiler="codex-cli",
            command=["codex", "exec", "--ephemeral"],
            daily_files=["daily/2026-05-11.md"],
            run_id="run",
            stdout_log=stdout_log,
            stderr_log=stderr_log,
            exit_code=0,
            status="success",
        )
        succeeded = self.common.load_compile_status(paths)
        self.assertEqual(succeeded["status"], "success")
        self.assertEqual(succeeded["exit_code"], 0)
        self.assertIn("line2", succeeded["stdout_tail"])
        self.assertEqual(succeeded["last_success_files"], ["daily/2026-05-11.md"])

        stderr_log.write_text("fatal error\n", encoding="utf-8")
        self.common.record_compile_failed(
            paths=paths,
            compiler="codex-cli",
            command=["codex", "exec", "--ephemeral"],
            daily_files=["daily/2026-05-12.md"],
            run_id="run",
            stdout_log=stdout_log,
            stderr_log=stderr_log,
            exit_code=2,
            error_summary="compile failed",
        )
        failed = self.common.load_compile_status(paths)
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["exit_code"], 2)
        self.assertEqual(failed["error_summary"], "compile failed")

        raw = (paths.state_dir / "compile_status.json").read_text(encoding="utf-8")
        parsed = json.loads(raw)
        self.assertEqual(parsed["status"], "failed")

    def test_compile_codex_bootstrap_creates_knowledge_dirs_index_and_log(self):
        repo = self.make_repo()
        compile_codex = self.load_compile_codex()
        (repo / "knowledge" / "index.md").unlink()
        paths = self.common.get_project_paths(repo)

        compile_codex.ensure_knowledge_bootstrap(paths)

        self.assertTrue((repo / "knowledge" / "concepts").is_dir())
        self.assertTrue((repo / "knowledge" / "connections").is_dir())
        self.assertTrue((repo / "knowledge" / "qa").is_dir())
        self.assertTrue((repo / "knowledge" / "index.md").exists())
        self.assertTrue((repo / "knowledge" / "log.md").exists())

    def test_compile_codex_validator_rejects_unsafe_paths(self):
        repo = self.make_repo()
        compile_codex = self.load_compile_codex()
        paths = self.common.get_project_paths(repo)
        compile_codex.ensure_knowledge_bootstrap(paths)

        invalid_paths = [
            "/tmp/evil.md",
            "../knowledge/index.md",
            "daily/2026-05-11.md",
            "knowledge/../daily/2026-05-11.md",
            "knowledge/private/secret.md",
        ]
        for invalid_path in invalid_paths:
            with self.subTest(path=invalid_path):
                result = {
                    "summary": "test",
                    "articles_created": [],
                    "articles_updated": [],
                    "connections_created": [],
                    "warnings": [],
                    "operations": [
                        {
                            "type": "write_file",
                            "path": invalid_path,
                            "content": "bad",
                        }
                    ],
                }
                with self.assertRaises(ValueError):
                    compile_codex.validate_compile_result(result, paths)

    def test_compile_codex_builds_safe_command(self):
        compile_codex = self.load_compile_codex()
        command = compile_codex.build_codex_command(
            codex_executable="codex",
            prompt_path=Path("/tmp/prompt.txt"),
            output_schema_path=Path("/tmp/schema.json"),
            output_file_path=Path("/tmp/result.json"),
            repo_root=Path("/tmp/repo"),
            model="gpt-5.5",
            reasoning_effort="high",
            timeout=120,
        )
        command_text = " ".join(str(part) for part in command)

        self.assertEqual(command[0:2], ["codex", "exec"])
        self.assertIn("--sandbox", command)
        self.assertIn("read-only", command)
        self.assertIn("--ephemeral", command)
        self.assertIn("--output-schema", command)
        self.assertIn("/tmp/schema.json", command_text)
        self.assertIn("--output-last-message", command)
        self.assertIn("/tmp/result.json", command_text)
        self.assertIn("--disable", command)
        self.assertIn("codex_hooks", command)
        self.assertIn("approval_policy", command_text)

    def test_compile_result_schema_requires_nullable_reason_for_operations(self):
        schema_path = REPO_ROOT / "scripts" / "schemas" / "compile_result.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        operation_items = schema["properties"]["operations"]["items"]

        self.assertIn("reason", operation_items["required"])
        self.assertEqual(operation_items["properties"]["reason"]["type"], ["string", "null"])

    def test_compile_codex_dry_run_does_not_call_codex(self):
        repo = self.make_repo()
        daily_path = repo / "daily" / "2026-05-11.md"
        daily_path.write_text("# Daily Log: 2026-05-11\n\nhello\n", encoding="utf-8")
        script = REPO_ROOT / "scripts" / "compile_codex.py"
        env = os.environ.copy()
        env["CODEX_EXECUTABLE"] = "/definitely/missing/codex"

        result = subprocess.run(
            [sys.executable, str(script), "--dry-run", "--file", str(daily_path)],
            cwd=repo,
            text=True,
            capture_output=True,
            check=True,
            env=env,
        )

        self.assertIn("[DRY RUN]", result.stdout)
        self.assertIn("codex exec", result.stdout)
        self.assertIn("compile_result.schema.json", result.stdout)
        self.assertIn("compile_status.json", result.stdout)


if __name__ == "__main__":
    unittest.main()
