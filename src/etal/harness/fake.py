"""The fake harness adapter: runs the scripted `fake_agent.py`, whose model name is a behaviour."""

import json
import sys
from collections.abc import Iterable

from etal.harness import fake_agent
from etal.harness.base import Event, Harness, Parser, Result, SessionStarted, Usage
from etal.harness.transcript import Entry, Kind, cost, raw, tokens
from etal.settings import ModelRef


class FakeHarness(Harness):
    """Starts the fake agent with `python` and the `script` path as the sandbox sees them. The
    defaults are the orchestrator's own, which fit a sandbox that shares its file system (the
    subprocess backend)."""

    def __init__(self, python: str = sys.executable, script: str = fake_agent.__file__) -> None:
        self._command = [python, script]

    def start_command(self, prompt: str, ref: ModelRef) -> list[str]:
        return [*self._command, "--model", ref.model, prompt]

    def resume_command(self, session_id: str, message: str, ref: ModelRef) -> list[str]:
        return [*self._command, "--model", ref.model, "--resume", session_id, message]

    def parser(self) -> Parser:
        return parse_line

    def transcribe(self, line: str) -> list[Entry]:
        try:
            data = json.loads(line)
        except ValueError:
            return raw(line)
        match data:
            case {"type": "session", "session_id": str(session_id)}:
                return [Entry(Kind.EVENT, session_id, "Session started")]
            case {"type": "usage", "input_tokens": int(used), "output_tokens": int(written)}:
                text = f"{tokens(used)} input · {tokens(written)} output"
                if isinstance(usd := data.get("cost_usd"), int | float):
                    text = f"{cost(usd)} · {text}"
                return [Entry(Kind.USAGE, text, "Used so far")]
            case {"type": "result", "ok": ok, "text": str(text)}:
                return [
                    Entry(Kind.EVENT, text, "Finished") if ok else Entry(Kind.ERROR, text, "Failed")
                ]
        return raw(line)


def parse_line(line: str) -> Iterable[Event]:
    try:
        data = json.loads(line)
    except ValueError:
        return []
    match data:
        case {"type": "session", "session_id": str(session_id)}:
            return [SessionStarted(session_id)]
        case {"type": "usage", "input_tokens": int(i), "output_tokens": int(o), "cost_usd": cost}:
            return [Usage(input_tokens=i, output_tokens=o, cost_usd=float(cost))]
        case {"type": "result", "ok": ok, "text": str(text)}:
            return [Result(None if ok else text)]
    return []
