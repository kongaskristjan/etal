"""Codex CLI's `--json` events as transcript entries.

Sub-agents run as threads of their own. The parent sees their lifecycle but no detailed logs.
"""

import json
from typing import Any

from etal.harness.transcript import (
    ARGUMENT_LIMIT,
    SAID_LIMIT,
    Entry,
    Kind,
    compact_json,
    excerpt,
    raw,
    shorten,
    tokens,
)


def transcribe(line: str) -> list[Entry]:
    if line == "Reading additional input from stdin. Close stdin to start the turn.":
        return []
    if line.startswith("Error: "):
        return [Entry(Kind.ERROR, shorten(line, SAID_LIMIT))]
    try:
        data = json.loads(line)
    except ValueError:
        return raw(line)
    if not isinstance(data, dict):
        return raw(line)
    item = data.get("item")
    match data.get("type"):
        case "thread.started":
            return [Entry(Kind.EVENT, str(data.get("thread_id") or ""), "Session started")]
        case "turn.started" | "item.updated":
            return []
        case "item.started" if isinstance(item, dict):
            return _started(item)
        case "item.completed" if isinstance(item, dict):
            return _completed(item, line)
        case "turn.completed":
            return [Entry(Kind.USAGE, _usage(data.get("usage")), "Turn finished")]
        case "turn.failed":
            error = data.get("error")
            message = error.get("message") if isinstance(error, dict) else None
            return [Entry(Kind.ERROR, shorten(str(message or ""), SAID_LIMIT), "Turn failed")]
        case "error":
            return [Entry(Kind.ERROR, shorten(str(data.get("message") or ""), SAID_LIMIT))]
    return raw(line)


def _started(item: dict) -> list[Entry]:
    """An item that takes time is shown when it starts; the others when they are complete."""
    match item.get("type"):
        case "command_execution":
            return [
                Entry(Kind.TOOL, shorten(str(item.get("command") or ""), ARGUMENT_LIMIT), "shell")
            ]
        case "mcp_tool_call":
            name = ".".join(str(item[key]) for key in ("server", "tool") if item.get(key))
            arguments = item.get("arguments")
            return [Entry(Kind.TOOL, compact_json(arguments) if arguments else "", name or "tool")]
        case "collab_tool_call":
            tool = str(item.get("tool") or "sub-agent")
            return [Entry(Kind.TOOL, shorten(str(item.get("prompt") or ""), ARGUMENT_LIMIT), tool)]
    return []


def _completed(item: dict, line: str) -> list[Entry]:
    text = str(item.get("text") or item.get("message") or "")
    match item.get("type"):
        case "agent_message":
            return [Entry(Kind.SAID, shorten(text, SAID_LIMIT))]
        case "reasoning":
            return [Entry(Kind.THINKING, shorten(text, SAID_LIMIT))]
        case "command_execution":
            status = item.get("exit_code")
            failed = status not in (0, None) or item.get("status") == "failed"
            output = excerpt(str(item.get("aggregated_output") or "")) or "(no output)"
            note = f"\n(exit status {status})" if status not in (0, None) else ""
            return [Entry(Kind.ERROR if failed else Kind.RESULT, output + note)]
        case "file_change":
            changes = [
                f"{change.get('kind', 'change')} {change.get('path', '')}"
                for change in item.get("changes") or ()
                if isinstance(change, dict)
            ]
            return [Entry(Kind.TOOL, shorten(", ".join(changes), ARGUMENT_LIMIT), "file change")]
        case "web_search":
            return [
                Entry(
                    Kind.TOOL, shorten(str(item.get("query") or ""), ARGUMENT_LIMIT), "web search"
                )
            ]
        case "error":
            return [Entry(Kind.ERROR, shorten(text, SAID_LIMIT))]
        case "sub_agent_activity":
            return [Entry(Kind.EVENT, str(item.get("kind") or ""), "Sub-agent")]
        case "collab_tool_call" if item.get("status") == "failed":
            return [Entry(Kind.ERROR, text or "Failed", str(item.get("tool") or "sub-agent"))]
        case "tool_call" if item.get("tool") == "exec":
            # The wrapper around one or more command_execution events.
            return []
        case "mcp_tool_call" | "todo_list" | "collab_tool_call":
            return []
    return raw(line)


def _usage(usage: Any) -> str:
    if not isinstance(usage, dict):
        return ""
    counts = (
        ("input", "input_tokens"),
        ("of it cached", "cached_input_tokens"),
        ("output", "output_tokens"),
    )
    return " · ".join(
        f"{tokens(usage[key])} {name}" for name, key in counts if isinstance(usage.get(key), int)
    )
