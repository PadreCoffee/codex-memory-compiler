"""Transcript parsing helpers for Codex hooks."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Message:
    role: str
    text: str
    timestamp: str | None = None


GENERATED_MEMORY_BLOCK_RE = re.compile(
    r"\n?BEGIN GENERATED CODEX MEMORY CONTEXT\n.*?\nEND GENERATED CODEX MEMORY CONTEXT\n?",
    re.S,
)


def strip_generated_memory_blocks(text: str) -> str:
    value = GENERATED_MEMORY_BLOCK_RE.sub("\n", text)
    value = re.sub(r"\n{3,}", "\n\n", value)
    return value.strip()


def _extract_text_from_content(content: object) -> str:
    if isinstance(content, str):
        return strip_generated_memory_blocks(content)

    parts: list[str] = []
    if isinstance(content, list):
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if isinstance(item.get("text"), str):
                    parts.append(item["text"])
                elif isinstance(item.get("content"), str):
                    parts.append(item["content"])
    elif isinstance(content, dict):
        if isinstance(content.get("text"), str):
            parts.append(content["text"])
    return strip_generated_memory_blocks(
        "\n".join(part.strip() for part in parts if part and part.strip())
    )


def _coerce_message(entry: dict) -> Message | None:
    timestamp = entry.get("timestamp")
    payload = entry.get("payload")
    if isinstance(payload, dict) and payload.get("type") == "message":
        role = payload.get("role", "")
        text = _extract_text_from_content(payload.get("content"))
        if role and text:
            return Message(role=role, text=text, timestamp=timestamp)

    nested = entry.get("message")
    if isinstance(nested, dict):
        role = nested.get("role", "")
        text = _extract_text_from_content(nested.get("content"))
        if role and text:
            return Message(role=role, text=text, timestamp=timestamp)

    role = entry.get("role", "")
    text = _extract_text_from_content(entry.get("content"))
    if role and text:
        return Message(role=role, text=text, timestamp=timestamp)

    return None


def load_messages(
    transcript_path: Path,
    limit: int = 30,
    allowed_roles: set[str] | None = None,
) -> list[Message]:
    messages: list[Message] = []
    allowed_roles = allowed_roles or {"user", "assistant"}
    if not transcript_path.exists():
        return messages

    with transcript_path.open(encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            message = _coerce_message(entry)
            if message and message.role in allowed_roles and message.text:
                messages.append(message)

    return messages[-limit:]
