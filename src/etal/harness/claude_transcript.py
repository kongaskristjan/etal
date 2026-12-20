"""Claude Code's stream-json lines as transcript entries, and the error of a `result` line.

Shown: what the agent wrote and thought, each tool call with its main argument, an excerpt of
each tool result, sub-agent activity (lines with `parent_tool_use_id`, and the `task_*` system
lines), errors, and the usage every `result` line reports for its turn. The API's streaming
events (`stream_event`) only repeat what the other lines say. The `task_*` lines of
Bash commands (`local_bash`; their notifications carry no usage) are not a sub-agent's: they are
shown for background commands only. Bookkeeping lines are left out; lines of an unknown kind are
shown raw.
"""

import dataclasses
import json
from typing import Any

from etal.harness.transcript import (
    ARGUMENT_LIMIT,
    SAID_LIMIT,
    Entry,
    Kind,
    compact_json,
    cost,
    excerpt,
    raw,
    shorten,
    tokens,
)

# System lines that say nothing a reader of the transcript needs.
_BOOKKEEPING = {
    "commands_changed", "background_tasks_changed", "task_updated", "thinking_tokens", "status",
}  # fmt: skip

# The argument that says most about a tool call, in order of preference.
_MAIN_ARGUMENTS = (
    "command", "file_path", "notebook_path", "path", "pattern", "url", "query", "skill",
    "description", "prompt",
)  # fmt: skip


def result_error(result: dict) -> str | None:
    """The error text of a result line, None if the turn succeeded."""
    if not result.get("is_error") and result.get("subtype", "success") == "success":
        return None
    for text in (result.get("result"), "; ".join(map(str, result.get("errors") or ()))):
        if isinstance(text, str) and text.strip():
            return text.strip()
    return str(result.get("subtype") or "error")


def transcribe(line: str) -> list[Entry]:
    try:
        data = json.loads(line)
    except ValueError:
        return raw(line)
    if not isinstance(data, dict):
        return raw(line)
    match data.get("type"):
        case "assistant":
            entries = _assistant(data)
        case "user":
            entries = _user(data)
        case "system":
            entries = _system(data, line)
        case "result":
            entries = _result(data)
        case "rate_limit_event":
            entries = _rate_limit(data)
        case "stream_event":
            entries = []  # they repeat the `assistant` lines; their usage is in `result`
        case _:
            entries = raw(line)
    sub_agent = None
    if data.get("parent_tool_use_id"):
        sub_agent = str(data.get("task_description") or data.get("subagent_type") or "")
    time = data.get("timestamp")
    return [
        dataclasses.replace(
            entry,
            sub_agent=entry.sub_agent if entry.sub_agent is not None else sub_agent,
            time=time if isinstance(time, str) else "",
        )
        for entry in entries
    ]


def _blocks(data: dict) -> list[Any]:
    """The content blocks of a message line; plain text content counts as one text block."""
    message = data.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return [block for block in content or () if isinstance(block, dict)]


def _assistant(data: dict) -> list[Entry]:
    entries = []
    for block in _blocks(data):
        match block:
            case {"type": "text", "text": str(text)} if data.get("error"):
                entries.append(Entry(Kind.ERROR, shorten(text, SAID_LIMIT), str(data["error"])))
            case {"type": "text", "text": str(text)}:
                entries.append(Entry(Kind.SAID, shorten(text, SAID_LIMIT)))
            case {"type": "thinking"}:
                if thinking := str(block.get("thinking") or "").strip():
                    entries.append(Entry(Kind.THINKING, shorten(thinking, SAID_LIMIT)))
            case {"type": "tool_use", "name": str(name)}:
                entries.append(Entry(Kind.TOOL, _call(name, block.get("input")), name))
            case _:
                entries.append(Entry(Kind.RAW, compact_json(block)))
    return entries


def _call(tool: str, arguments: Any) -> str:
    """What a tool was called with, as one short text: a command, a path, a sub-agent's task."""
    if not isinstance(arguments, dict):
        return compact_json(arguments)
    if tool in ("Agent", "Task") and arguments.get("description"):
        kind = arguments.get("subagent_type")
        return shorten(f"{arguments['description']}{f' ({kind})' if kind else ''}", ARGUMENT_LIMIT)
    for name in _MAIN_ARGUMENTS:
        if isinstance(arguments.get(name), str):
            return shorten(arguments[name], ARGUMENT_LIMIT)
    return compact_json(arguments) if arguments else ""


def _user(data: dict) -> list[Entry]:
    entries = []
    for block in _blocks(data):
        match block:
            case {"type": "tool_result"}:
                kind = Kind.ERROR if block.get("is_error") else Kind.RESULT
                text = excerpt(_result_text(block.get("content")))
                entries.append(Entry(kind, text or "(no output)"))
            case {"type": "text", "text": str(text)}:
                entries.append(Entry(Kind.EVENT, shorten(text, SAID_LIMIT), "Message to the agent"))
            case _:
                entries.append(Entry(Kind.RAW, compact_json(block)))
    return entries


def _result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    parts = []
    for part in content if isinstance(content, list) else ():
        match part:
            case {"type": "text", "text": str(text)}:
                parts.append(text)
            case {"type": str(kind)}:
                parts.append(f"[{kind}]")
    return "\n".join(parts)


def _system(data: dict, line: str) -> list[Entry]:
    subtype = data.get("subtype")
    task = _task_usage(data.get("usage"))
    match subtype:
        case "init":
            parts = (data.get("model"), _version(data), data.get("cwd"))
            return [Entry(Kind.EVENT, " · ".join(filter(None, parts)), "Session started")]
        case "task_started" if data.get("task_type") == "local_bash":
            if not data.get("is_backgrounded"):
                return []  # a slow Bash call, shown by its tool call and result
            name = str(data.get("description") or "")
            return [Entry(Kind.EVENT, name, "Background command started")]
        case "task_started":
            name = str(data.get("description") or "")
            prompt = shorten(str(data.get("prompt") or ""), ARGUMENT_LIMIT)
            return [Entry(Kind.EVENT, prompt, "Sub-agent started", sub_agent=name)]
        case "task_progress":
            text = " · ".join(filter(None, (str(data.get("description") or ""), task)))
            return [Entry(Kind.EVENT, text, sub_agent="")]
        case "task_notification" if "usage" not in data:  # a command's: sub-agents report usage
            if not data.get("output_file"):
                return []  # a slow Bash call in the foreground
            summary = shorten(str(data.get("summary") or ""), SAID_LIMIT)
            return [
                Entry(Kind.EVENT, summary, f"Background command {data.get('status') or 'ended'}")
            ]
        case "task_notification":
            label = f"Sub-agent {data.get('status') or 'ended'}"
            summary = shorten(str(data.get("summary") or ""), SAID_LIMIT)
            usage = [Entry(Kind.USAGE, task, sub_agent="")] if task else []
            return [Entry(Kind.EVENT, summary, label, sub_agent=""), *usage]
        case "compact_boundary":
            return [Entry(Kind.EVENT, label="Context compacted")]
    return [] if subtype in _BOOKKEEPING else raw(line)


def _version(data: dict) -> str:
    version = data.get("claude_code_version")
    return f"Claude Code {version}" if version else ""


def _task_usage(usage: Any) -> str:
    """The running totals a sub-agent's task lines carry."""
    if not isinstance(usage, dict):
        return ""
    parts = []
    if isinstance(count := usage.get("total_tokens"), int):
        parts.append(f"{tokens(count)} tokens")
    if isinstance(count := usage.get("tool_uses"), int):
        parts.append(f"{count} tool call{'' if count == 1 else 's'}")
    if isinstance(ms := usage.get("duration_ms"), int | float):
        parts.append(f"{ms / 1000:.1f} s")
    return " · ".join(parts)


def _result(data: dict) -> list[Entry]:
    """The end of a turn: its error if it failed, and what it used."""
    entries = []
    if error := result_error(data):
        entries.append(Entry(Kind.ERROR, shorten(error, SAID_LIMIT), "Turn failed"))
    parts = []
    if isinstance(turns := data.get("num_turns"), int):
        parts.append(f"{turns} turn{'' if turns == 1 else 's'}")
    if isinstance(ms := data.get("duration_ms"), int | float):
        parts.append(f"{ms / 1000:.1f} s")
    models = data.get("model_usage_since_last_result")
    used = [usage for usage in (models or {}).values() if isinstance(usage, dict)]

    def total(key: str) -> float:
        return sum(usage.get(key) or 0 for usage in used)

    if used:
        parts.append(cost(total("costUSD")))
        counts = (
            ("input", "inputTokens"),
            ("output", "outputTokens"),
            ("cache read", "cacheReadInputTokens"),
            ("cache write", "cacheCreationInputTokens"),
        )
        parts += [f"{tokens(int(total(key)))} {name}" for name, key in counts if total(key)]
    entries.append(Entry(Kind.USAGE, " · ".join(parts), "Turn finished"))
    return entries


def _rate_limit(data: dict) -> list[Entry]:
    info = data.get("rate_limit_info")
    if isinstance(info, dict) and info.get("status") == "allowed":
        return []
    return [Entry(Kind.ERROR, compact_json(info), "Rate limit")]
