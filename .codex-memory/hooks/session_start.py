#!/usr/bin/env python3
"""Codex SessionStart hook for memory injection."""

from __future__ import annotations

import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR.parent / "scripts"))

from common import (
    build_session_context,
    get_logger,
    get_project_paths,
    hook_noop_payload,
    hooks_disabled,
    parse_hook_input,
)


def main() -> int:
    hook_input = parse_hook_input(sys.stdin.read())
    if hooks_disabled():
        print(json.dumps(hook_noop_payload("SessionStart"), ensure_ascii=False))
        return 0
    paths = get_project_paths(hook_input.get("cwd"))
    logger = get_logger(paths, "session_start")

    try:
        context = build_session_context(paths)
        payload = {
            "hookSpecificOutput": {
                "hookEventName": "SessionStart",
                "additionalContext": context,
            }
        }
        print(json.dumps(payload, ensure_ascii=False))
        logger.info("Injected %d chars of memory context.", len(context))
    except Exception as exc:  # pragma: no cover - defensive
        logger.error("SessionStart hook failed: %s", exc)
        print(json.dumps({"continue": True}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
