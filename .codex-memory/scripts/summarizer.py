"""Heuristic memory extraction for Codex session hooks."""

from __future__ import annotations

import re
from pathlib import Path

from transcript import Message, strip_generated_memory_blocks

MAX_ITEM_LEN = 240

SECRET_PATTERNS = [
    (re.compile(r"sk-[A-Za-z0-9_-]{12,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9._-]{8,}"), "Bearer [REDACTED]"),
    (re.compile(r"(?i)(api[_-]?key|token|secret|password)\s*[:=]\s*([^\s,;]+)"), r"\1=[REDACTED]"),
]

DECISION_RE = re.compile(
    r"(?i)\b(decid|choose|prefer|use\b|using\b|adopt|keep\b|implement|approach|architecture|pattern|should|must|plan)\b"
)
LESSON_RE = re.compile(
    r"(?i)\b(error|bug|fix|issue|gotcha|warning|failed|failure|avoid|important|remember)\b"
)
ACTION_RE = re.compile(
    r"(?i)\b(todo|follow up|next step|remaining|pending|need to|later|manual check|should add|should update)\b"
)
COMMAND_RE = re.compile(r"`([^`\n]{3,160})`")


def sanitize_text(text: str) -> str:
    value = strip_generated_memory_blocks(text).strip()
    for pattern, replacement in SECRET_PATTERNS:
        value = pattern.sub(replacement, value)
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    value = re.sub(r"```.*?```", "[code omitted]", value, flags=re.S)
    value = re.sub(r"\n{3,}", "\n\n", value)
    return value.strip()


def normalize_excerpt(text: str, max_len: int = MAX_ITEM_LEN) -> str:
    value = sanitize_text(text)
    value = re.sub(r"\s+", " ", value)
    if len(value) > max_len:
        value = value[: max_len - 3].rstrip() + "..."
    return value


def _deduped_matches(messages: list[Message], regex: re.Pattern[str], limit: int) -> list[str]:
    items: list[str] = []
    seen: set[str] = set()
    for message in reversed(messages):
        excerpt = normalize_excerpt(message.text)
        if len(excerpt) < 24 or not regex.search(excerpt):
            continue
        key = excerpt.lower()
        if key in seen:
            continue
        seen.add(key)
        role = message.role.capitalize()
        items.append(f"- {role}: {excerpt}")
        if len(items) >= limit:
            break
    return list(reversed(items))


def collect_commands(messages: list[Message], limit: int = 4) -> list[str]:
    seen: set[str] = set()
    commands: list[str] = []
    for message in reversed(messages):
        for candidate in COMMAND_RE.findall(message.text):
            cleaned = normalize_excerpt(candidate, max_len=120)
            if "/" not in cleaned and " " not in cleaned and "-" not in cleaned:
                continue
            if cleaned.lower() in seen:
                continue
            seen.add(cleaned.lower())
            commands.append(f"- Useful command: `{cleaned}`")
            if len(commands) >= limit:
                return list(reversed(commands))
    return list(reversed(commands))


def choose_context(
    messages: list[Message],
    prompt_text: str | None,
    cwd: str | None,
) -> str:
    for candidate in [prompt_text, *(m.text for m in messages if m.role == "user")]:
        if candidate:
            return normalize_excerpt(candidate, max_len=220)
    if cwd:
        return f"Worked in {Path(cwd).name}."
    return "Worked on project maintenance and implementation details."


def build_daily_entry(
    messages: list[Message],
    session_id: str,
    model: str | None = None,
    cwd: str | None = None,
    prompt_text: str | None = None,
    last_assistant_message: str | None = None,
) -> str:
    all_messages = list(messages)
    if prompt_text:
        all_messages.insert(0, Message(role="user", text=prompt_text))
    if last_assistant_message:
        all_messages.append(Message(role="assistant", text=last_assistant_message))

    context = choose_context(all_messages, prompt_text, cwd)
    key_exchanges: list[str] = []
    for message in all_messages[-8:]:
        excerpt = normalize_excerpt(message.text)
        if len(excerpt) < 24:
            continue
        key_exchanges.append(f"- {message.role.capitalize()}: {excerpt}")
        if len(key_exchanges) >= 4:
            break

    decisions = _deduped_matches(all_messages, DECISION_RE, limit=4)
    lessons = _deduped_matches(all_messages, LESSON_RE, limit=4)
    actions = _deduped_matches(all_messages, ACTION_RE, limit=3)
    commands = collect_commands(all_messages, limit=3)

    if commands:
        key_exchanges.extend(commands)
        key_exchanges = key_exchanges[:6]

    lines = [
        f"**Session ID:** {session_id}",
        f"**Model:** {model or 'unknown'}",
    ]
    if cwd:
        lines.append(f"**Working Directory:** {cwd}")
    lines.extend(
        [
            "",
            f"**Context:** {context}",
            "",
        ]
    )

    if key_exchanges:
        lines.append("**Key Exchanges:**")
        lines.extend(key_exchanges)
        lines.append("")

    if decisions:
        lines.append("**Decisions Made:**")
        lines.extend(decisions)
        lines.append("")

    if lessons:
        lines.append("**Lessons Learned:**")
        lines.extend(lessons)
        lines.append("")

    if actions:
        lines.append("**Action Items:**")
        lines.extend(actions)
        lines.append("")

    if not any([key_exchanges, decisions, lessons, actions]):
        lines.append("**Key Exchanges:**")
        lines.append("- Session was captured, but no durable memory signal was confidently extracted.")
        lines.append("")

    return "\n".join(lines).rstrip()
