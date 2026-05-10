from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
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


if __name__ == "__main__":
    unittest.main()
