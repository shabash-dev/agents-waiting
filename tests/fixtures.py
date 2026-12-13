"""Synthetic session files in the shapes Claude Code and Codex write. No real session is copied here."""

from __future__ import annotations

import datetime as dt
import json
import os
import uuid
from pathlib import Path


def stamp(t: float) -> str:
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).isoformat().replace("+00:00", "Z")


def write(path: Path, records: list[dict], mtime: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records))
    os.utime(path, (mtime, mtime))
    return path


# ---- Claude Code ---------------------------------------------------------------------------------------------------

class Claude:
    """Builds one Claude Code transcript, one record per call, a second apart, ending at `end`."""

    def __init__(self, cwd: str, end: float, sid: str | None = None):
        self.cwd, self.end, self.sid = cwd, end, sid or str(uuid.uuid4())
        self.records: list[dict] = [{"type": "permission-mode", "permissionMode": "default", "sessionId": self.sid}]
        self.n = 0

    def _add(self, kind: str, message: dict, **extra) -> "Claude":
        self.n += 1
        self.records.append({"type": kind, "message": message, "cwd": self.cwd, "sessionId": self.sid,
                             "isSidechain": False, "uuid": str(uuid.uuid4()), "timestamp": None, **extra})
        return self

    def prompt(self, text: str) -> "Claude":
        return self._add("user", {"role": "user", "content": text})

    def meta(self, text: str) -> "Claude":
        return self._add("user", {"role": "user", "content": text}, isMeta=True)

    def say(self, text: str, stop: str | None = "end_turn") -> "Claude":
        return self._add("assistant", {"role": "assistant", "stop_reason": stop,
                                       "content": [{"type": "text", "text": text}]})

    def think(self) -> "Claude":
        return self._add("assistant", {"role": "assistant", "stop_reason": None,
                                       "content": [{"type": "thinking", "thinking": "..."}]})

    def tool(self, name: str, tid: str, **args) -> "Claude":
        return self._add("assistant", {"role": "assistant", "stop_reason": "tool_use",
                                       "content": [{"type": "tool_use", "id": tid, "name": name, "input": args}]})

    def result(self, tid: str) -> "Claude":
        return self._add("user", {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid,
                                                                 "content": "ok"}]})

    def interrupt(self) -> "Claude":
        return self._add("user", {"role": "user", "content": [{"type": "text",
                                                                 "text": "[Request interrupted by user]"}]})

    def sidechain(self, text: str) -> "Claude":
        return self._add("user", {"role": "user", "content": text}, isSidechain=True)

    def save(self, home: Path) -> Path:
        for i, r in enumerate(x for x in self.records if "timestamp" in x):
            r["timestamp"] = stamp(self.end - (self.n - 1 - i))
        folder = "-" + self.cwd.strip("/").replace("/", "-")
        return write(home / "projects" / folder / f"{self.sid}.jsonl", self.records, self.end)


# ---- Codex ---------------------------------------------------------------------------------------------------------

class Codex:
    """Builds one Codex rollout file."""

    def __init__(self, cwd: str, end: float, sid: str | None = None, subagent: bool = False):
        self.cwd, self.end, self.sid = cwd, end, sid or str(uuid.uuid4())
        source = {"subagent": {"thread_spawn": {"parent_thread_id": str(uuid.uuid4())}}} if subagent else "cli"
        self.records = [{"type": "session_meta", "timestamp": stamp(end),
                         "payload": {"id": self.sid, "cwd": cwd, "source": source, "cli_version": "0.0.0"}}]

    def _add(self, kind: str, payload: dict) -> "Codex":
        self.records.append({"type": kind, "timestamp": stamp(self.end), "payload": payload})
        return self

    def start(self, text: str) -> "Codex":
        self._add("event_msg", {"type": "task_started"})
        return self._add("response_item", {"type": "message", "role": "user",
                                           "content": [{"type": "input_text", "text": text}]})

    def say(self, text: str) -> "Codex":
        return self._add("response_item", {"type": "message", "role": "assistant",
                                           "content": [{"type": "output_text", "text": text}]})

    def call(self, cid: str) -> "Codex":
        return self._add("response_item", {"type": "function_call", "name": "shell", "call_id": cid,
                                           "arguments": "{}"})

    def output(self, cid: str) -> "Codex":
        return self._add("response_item", {"type": "function_call_output", "call_id": cid, "output": "ok"})

    def complete(self, text: str) -> "Codex":
        return self._add("event_msg", {"type": "task_complete", "last_agent_message": text})

    def abort(self) -> "Codex":
        return self._add("event_msg", {"type": "turn_aborted"})

    def save(self, home: Path) -> Path:
        day = dt.datetime.fromtimestamp(self.end)
        name = f"rollout-{day:%Y-%m-%dT%H-%M-%S}-{self.sid}.jsonl"
        return write(home / "sessions" / f"{day:%Y}" / f"{day:%m}" / f"{day:%d}" / name, self.records, self.end)
