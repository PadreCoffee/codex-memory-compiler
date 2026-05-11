#!/usr/bin/env python3
"""Codex Stop hook for durable memory capture."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR.parent / "scripts"))

from common import (
    append_daily_entry,
    get_logger,
    get_project_paths,
    hook_noop_payload,
    hooks_disabled,
    load_prompt_snapshot,
    parse_hook_input,
    remove_prompt_snapshot,
    spawn_compile,
)
from summarizer import build_daily_entry, sanitize_text
from transcript import load_messages


def main() -> int:
    hook_input = parse_hook_input(sys.stdin.read())
    if hooks_disabled():
        print(json.dumps(hook_noop_payload("Stop"), ensure_ascii=False))
        return 0
    paths = get_project_paths(hook_input.get("cwd"))
    logger = get_logger(paths, "stop")

    try:
        session_id = hook_input.get("session_id", "unknown")
        transcript_path = hook_input.get("transcript_path")
        model = hook_input.get("model")
        cwd = hook_input.get("cwd")
        last_assistant_message = sanitize_text(
            hook_input.get("last_assistant_message") or ""
        )

        messages = []
        if transcript_path and isinstance(transcript_path, str):
            messages = load_messages(Path(transcript_path), limit=30)

        snapshot = load_prompt_snapshot(paths, session_id) or {}
        prompt_text = snapshot.get("prompt")

        entry = build_daily_entry(
            messages=messages,
            session_id=session_id,
            model=model,
            cwd=cwd,
            prompt_text=prompt_text,
            last_assistant_message=last_assistant_message,
        )

        captured_at = datetime.now(timezone.utc).astimezone()
        wrote_entry = append_daily_entry(
            paths=paths,
            session_id=session_id,
            entry_body=entry,
            title="Codex Session",
            captured_at=captured_at,
        )
        daily_path = paths.daily_dir / f"{captured_at.strftime('%Y-%m-%d')}.md"

        if wrote_entry:
            logger.info("Wrote Codex memory entry for session %s.", session_id)
            spawn_compile(paths, daily_path, logger)
        else:
            logger.info("Skipped duplicate Codex memory entry for session %s.", session_id)

        remove_prompt_snapshot(paths, session_id)
        print(json.dumps({"continue": True}))
    except Exception as exc:  # pragma: no cover - defensive
        logger.error("Stop hook failed: %s", exc)
        print(json.dumps({"continue": True, "systemMessage": "Codex memory hook failed open."}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
