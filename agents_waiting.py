#!/usr/bin/env python3
"""List every Claude Code and Codex session on this machine, and which ones are waiting for you.

Reads the session files the two tools already write:

    Claude Code  ~/.claude/projects/<project>/<session>.jsonl   ($CLAUDE_CONFIG_DIR moves ~/.claude)
    Codex        ~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl     ($CODEX_HOME moves ~/.codex)

Only reads them. Nothing is written, and nothing is sent anywhere.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path

__version__ = "0.1.0"

# A tool call with no result for this long is most likely a permission prompt on screen.
# It can also be a slow tool, which is why the state reads "approve?".
PENDING_TOOL_SECONDS = 60
# Claude Code's Bash tool stops a command at its timeout (2 minutes unless the call sets one), so a Bash call
# with no result past its timeout plus this grace was never started: it's waiting for your yes.
BASH_DEFAULT_TIMEOUT = 120
BASH_GRACE_SECONDS = 30
# Tools that run for a long time by design (another agent, a watcher). Pending on these means working.
LONG_TOOLS = {"Task", "Agent", "Monitor", "Workflow"}
# A session whose last word is yours, untouched this long, has probably stopped (closed or crashed).
STALLED_SECONDS = 10 * 60
# How much of the end of each file to read first. Sessions grow to many MB; the state is in the last few events.
TAIL_BYTES = 512 * 1024

# Waiting states: the agent has stopped and the next move is yours.
WAITING = {
    "reply": "finished its turn",
    "question": "asked you a question",
    "plan": "wants a yes on its plan",
    "approve?": "a tool call has no result yet, usually a permission prompt",
    "stopped": "was interrupted",
}
# Not waiting.
BUSY = {
    "working": "is working",
    "stalled": "your message has had no answer for 10+ minutes",
}

ASK_TOOLS = {"AskUserQuestion": "question", "ExitPlanMode": "plan"}


@dataclass
class Session:
    tool: str            # "claude" or "codex"
    id: str
    state: str           # a key of WAITING or BUSY
    project: str         # the folder's name
    cwd: str             # the full folder
    last_activity: float  # unix time
    last_message: str    # the start of the agent's last message, one line
    file: str

    @property
    def waiting(self) -> bool:
        return self.state in WAITING

    @property
    def resume(self) -> str:
        cmd = f"claude --resume {self.id}" if self.tool == "claude" else f"codex resume {self.id}"
        return f"cd {shell_quote(self.cwd)} && {cmd}" if self.cwd else cmd


def shell_quote(s: str) -> str:
    return s if re.fullmatch(r"[\w@%+=:,./~-]+", s) else "'" + s.replace("'", "'\\''") + "'"


# ---- reading files -------------------------------------------------------------------------------------------------

def read_tail(path: Path, nbytes: int) -> list[dict]:
    """The JSON records in the last nbytes of a .jsonl file (all of it if smaller). Bad lines are skipped."""
    with path.open("rb") as fh:
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        start = max(0, size - nbytes)
        fh.seek(start)
        data = fh.read()
    lines = data.split(b"\n")
    if start > 0:
        lines = lines[1:]  # the first line is cut part way
    out = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


def read_first(path: Path) -> dict:
    try:
        with path.open("rb") as fh:
            rec = json.loads(fh.readline() or b"{}")
        return rec if isinstance(rec, dict) else {}
    except (OSError, ValueError):
        return {}


def parse_time(s) -> float | None:
    if not isinstance(s, str) or not s:
        return None
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def one_line(text: str, width: int = 200) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= width else text[: width - 1] + "…"


def text_of(content) -> str:
    """The plain text in a message's content (a string, or a list of blocks)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for b in content:
            if isinstance(b, dict) and b.get("type") in ("text", "output_text", "input_text"):
                parts.append(str(b.get("text", "")))
        return "\n".join(parts)
    return ""


# ---- Claude Code ---------------------------------------------------------------------------------------------------

def patience(block: dict) -> float:
    """How long a Claude Code tool call can run with no result before it's more likely waiting for your yes."""
    name = block.get("name")
    args = block.get("input") if isinstance(block.get("input"), dict) else {}
    if name in LONG_TOOLS or args.get("run_in_background"):
        return float("inf")
    if name == "Bash":
        try:
            timeout = float(args.get("timeout") or 0) / 1000
        except (TypeError, ValueError):
            timeout = 0
        return (timeout or BASH_DEFAULT_TIMEOUT) + BASH_GRACE_SECONDS
    return PENDING_TOOL_SECONDS


def describe(block: dict) -> str:
    """What a pending Claude Code tool call wants, in one line: "Bash: npm test"."""
    name = str(block.get("name", ""))
    args = block.get("input") if isinstance(block.get("input"), dict) else {}
    if name == "AskUserQuestion":
        qs = args.get("questions")
        if isinstance(qs, list) and qs and isinstance(qs[0], dict) and qs[0].get("question"):
            return str(qs[0]["question"])
    for key in ("command", "file_path", "url", "pattern", "description"):
        if args.get(key):
            return f"{name}: {args[key]}"
    return name


def claude_state(records: list[dict], idle: float) -> tuple[str, str, str, float | None]:
    """(state, last agent message, cwd, time of the last message) from a Claude Code transcript's records."""
    cwd = ""
    last_ts = None
    last_text = ""
    state = None
    pending: dict[str, dict] = {}  # tool_use id -> the tool_use block, waiting for its result
    for rec in records:
        if rec.get("cwd"):
            cwd = rec["cwd"]
        kind = rec.get("type")
        if kind not in ("user", "assistant") or rec.get("isSidechain"):
            continue
        msg = rec.get("message")
        if not isinstance(msg, dict):
            continue
        content = msg.get("content")
        blocks = content if isinstance(content, list) else []
        ts = parse_time(rec.get("timestamp"))
        if ts:
            last_ts = ts
        if kind == "assistant":
            text = text_of(content)
            if text.strip():
                last_text = text
            for b in blocks:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    pending[str(b.get("id"))] = b
            if pending:
                state = "tool"
            elif msg.get("stop_reason") in ("end_turn", "stop_sequence", "max_tokens"):
                state = "reply"
            elif text.strip():
                state = "reply"  # older files leave stop_reason empty on the final message
            else:
                state = "working"  # thinking, still streaming
            continue
        # a user record: a tool result, a prompt, or a note Claude Code adds
        results = [b for b in blocks if isinstance(b, dict) and b.get("type") == "tool_result"]
        for b in results:
            pending.pop(str(b.get("tool_use_id")), None)
        if results:
            state = "tool" if pending else "working"
            continue
        if rec.get("isMeta"):
            continue
        text = text_of(content).lstrip()
        if text.startswith("[Request interrupted"):
            state, pending = "stopped", {}
        elif text.startswith(("<local-command-stdout>", "<command-name>", "<local-command-caveat>")):
            # a slash command like /clear or /model ran; nothing was sent to the agent
            if state is None:
                state = "reply"
        else:
            state, pending = "working", {}
    if state == "tool":
        ask = [b for b in pending.values() if b.get("name") in ASK_TOOLS]
        if ask:
            state = ASK_TOOLS[ask[0]["name"]]
            question = describe(ask[0])
            if question != ask[0]["name"]:
                last_text = question
        elif all(idle >= patience(b) for b in pending.values()):
            state = "approve?"
            last_text = describe(next(iter(pending.values())))
        else:
            state = "working"
    elif state == "working" and idle >= STALLED_SECONDS:
        state = "stalled"
    return state or "", last_text, cwd, last_ts


def claude_sessions(root: Path, since: float | None, now: float) -> list[Session]:
    projects = root / "projects"
    if not projects.is_dir():
        return []
    out = []
    # One level down only: <project>/<session>.jsonl. Subagents' files sit deeper and aren't sessions you resume.
    for path in projects.glob("*/*.jsonl"):
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if since is not None and mtime < since:
            continue
        idle = max(0.0, now - mtime)
        nbytes = TAIL_BYTES
        while True:
            try:
                records = read_tail(path, nbytes)
            except OSError:
                records = None
                break
            state, text, cwd, ts = claude_state(records, idle)
            if state or nbytes >= path.stat().st_size:
                break
            nbytes *= 8
        if not records or not state:
            continue
        sid = next((r.get("sessionId") for r in reversed(records) if r.get("sessionId")), None) or path.stem
        out.append(Session("claude", str(sid), state, Path(cwd).name if cwd else path.parent.name, cwd,
                           mtime, one_line(text), str(path)))
    return out


# ---- Codex ---------------------------------------------------------------------------------------------------------

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


def codex_state(records: list[dict], idle: float) -> tuple[str, str, str]:
    """(state, last agent message, cwd) from a Codex rollout's records."""
    cwd = ""
    last_text = ""
    state = None
    pending: set[str] = set()
    for rec in records:
        p = rec.get("payload")
        if not isinstance(p, dict):
            continue
        kind, sub = rec.get("type"), p.get("type")
        if kind in ("session_meta", "turn_context") and p.get("cwd"):
            cwd = p["cwd"]
        if kind == "event_msg":
            if sub == "task_started":
                state, pending = "working", set()
            elif sub == "task_complete":
                state, pending = "reply", set()
                if p.get("last_agent_message"):
                    last_text = str(p["last_agent_message"])
            elif sub == "turn_aborted":
                state, pending = "stopped", set()
            elif sub == "agent_message" and p.get("message"):
                last_text = str(p["message"])
        elif kind == "response_item":
            if sub == "message" and p.get("role") == "assistant":
                t = text_of(p.get("content"))
                if t.strip():
                    last_text = t
            elif sub in ("function_call", "custom_tool_call", "local_shell_call"):
                pending.add(str(p.get("call_id")))
                state = "tool"
            elif sub in ("function_call_output", "custom_tool_call_output", "local_shell_call_output"):
                pending.discard(str(p.get("call_id")))
                state = "tool" if pending else "working"
    if state == "tool":
        state = "approve?" if idle >= PENDING_TOOL_SECONDS else "working"
    elif state == "working" and idle >= STALLED_SECONDS:
        state = "stalled"
    return state or "", last_text, cwd


def codex_sessions(root: Path, since: float | None, now: float) -> list[Session]:
    sessions = root / "sessions"
    if not sessions.is_dir():
        return []
    out = []
    for path in sessions.rglob("*.jsonl"):
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if since is not None and mtime < since:
            continue
        first = read_first(path)
        meta = first.get("payload") if first.get("type") == "session_meta" else None
        meta = meta if isinstance(meta, dict) else {}
        if isinstance(meta.get("source"), dict) and "subagent" in meta["source"]:
            continue  # a helper started by another Codex session, not one you talk to
        try:
            records = read_tail(path, TAIL_BYTES)
        except OSError:
            continue
        state, text, cwd = codex_state([first, *records], max(0.0, now - mtime))
        if not state:
            continue
        found = UUID.findall(path.stem)
        sid = meta.get("id") or (found[-1] if found else path.stem)
        cwd = cwd or meta.get("cwd", "")
        out.append(Session("codex", str(sid), state, Path(cwd).name if cwd else "?", cwd, mtime, one_line(text),
                           str(path)))
    return out


# ---- output --------------------------------------------------------------------------------------------------------

def ago(seconds: float) -> str:
    s = int(max(0, seconds))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m"
    if s < 86400:
        return f"{s // 3600}h"
    return f"{s // 86400}d"


def parse_since(text: str) -> float | None:
    """Seconds in "30m", "2h", "3d", "1w"; None for "all"."""
    if text == "all":
        return None
    m = re.fullmatch(r"(\d+)\s*([smhdw])", text.strip().lower())
    if not m:
        raise argparse.ArgumentTypeError(f"--since takes a number and a unit, like 30m, 2h, 3d or 1w (or all), not {text!r}")
    return int(m.group(1)) * {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}[m.group(2)]


def table(rows: list[Session], now: float, width: int) -> list[str]:
    heads = ["STATE", "AGENT", "PROJECT", "IDLE", "SESSION", "LAST MESSAGE"]
    cells = [[r.state, r.tool, r.project, ago(now - r.last_activity), r.id, r.last_message] for r in rows]
    widths = [max(len(h), *(len(c[i]) for c in cells)) for i, h in enumerate(heads[:-1])]
    lines = []
    for row in [heads, *cells]:
        line = "  ".join(c.ljust(w) for c, w in zip(row, widths)) + "  "
        room = max(10, width - len(line))
        last = row[-1]
        lines.append((line + (last if len(last) <= room else last[: room - 1] + "…")).rstrip())
    return lines


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="agents-waiting",
        description="List the Claude Code and Codex sessions on this machine that are waiting for you.",
        epilog="States: " + "; ".join(f"{k} = {v}" for k, v in {**WAITING, **BUSY}.items())
        + ". Reads local files only and sends nothing anywhere.")
    ap.add_argument("--all", action="store_true", help="show every session, including ones still working")
    ap.add_argument("--json", action="store_true", help="print JSON, one object per session, with the resume command")
    ap.add_argument("--since", default="24h", metavar="AGE",
                    help="only sessions active within AGE, like 30m, 2h, 3d or all (default 24h)")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = ap.parse_args(argv)
    try:
        window = parse_since(args.since)
    except argparse.ArgumentTypeError as e:
        ap.error(str(e))

    now = time.time()
    since = None if window is None else now - window
    claude_root = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    codex_root = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    found = claude_sessions(claude_root, since, now) + codex_sessions(codex_root, since, now)
    found.sort(key=lambda s: (not s.waiting, -s.last_activity))
    shown = found if args.all else [s for s in found if s.waiting]

    if args.json:
        out = []
        for s in shown:
            d = asdict(s)
            d.update(waiting=s.waiting, resume=s.resume,
                     last_activity=dt.datetime.fromtimestamp(s.last_activity, dt.timezone.utc).isoformat())
            out.append(d)
        json.dump(out, sys.stdout, indent=2, ensure_ascii=False)
        print()
        return 0

    waiting = sum(s.waiting for s in found)
    span = "ever" if window is None else f"in the last {args.since.strip()}"
    print(f"{waiting} of {len(found)} sessions active {span} are waiting for you.")
    if shown:
        print()
        width = int(os.environ.get("COLUMNS") or 0) or (os.get_terminal_size().columns if sys.stdout.isatty() else 120)
        for line in table(shown, now, width):
            print(line)
        print("\nResume one from its project's folder: claude --resume <session>, or codex resume <session>.\n"
              "--json prints each session's full resume command.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
