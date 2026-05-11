#!/usr/bin/env python3
"""Codex UserPromptSubmit hook for lightweight prompt snapshots."""

from __future__ import annotations

import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR.parent / "scripts"))

from common import (
    get_logger,
    get_project_paths,
    hook_noop_payload,
    hooks_disabled,
    parse_hook_input,
    store_prompt_snapshot,
)
from summarizer import normalize_excerpt, sanitize_text


def main() -> int:
    hook_input = parse_hook_input(sys.stdin.read())
    if hooks_disabled():
        print(json.dumps(hook_noop_payload("UserPromptSubmit"), ensure_ascii=False))
        return 0
    paths = get_project_paths(hook_input.get("cwd"))
    logger = get_logger(paths, "user_prompt_submit")

    try:
        session_id = hook_input.get("session_id", "unknown")
        prompt = sanitize_text(hook_input.get("prompt", ""))
        if prompt:
            store_prompt_snapshot(
                paths,
                session_id,
                {
                    "session_id": session_id,
                    "turn_id": hook_input.get("turn_id"),
                    "prompt": prompt,
                    "prompt_excerpt": normalize_excerpt(prompt, max_len=240),
                },
            )
            logger.info("Stored prompt snapshot for session %s.", session_id)
        print(json.dumps({"continue": True}))
    except Exception as exc:  # pragma: no cover - defensive
        logger.error("UserPromptSubmit hook failed: %s", exc)
        print(json.dumps({"continue": True}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
