# agents-waiting

I keep a lot of Claude Code and Codex sessions open at once, and the question I ask most is "which one is waiting on me?" This command answers it. It lists every session on your machine and puts the ones waiting for you first.

```
$ agents-waiting
4 of 6 sessions active in the last 24h are waiting for you.

STATE     AGENT   PROJECT      IDLE  SESSION                               LAST MESSAGE
reply     claude  checkout     40s   67379e86-2462-43fc-a1ef-4c8f1b64cb30  Found it: the test raced the price…
approve?  claude  billing-api  6m    47e67ac2-e42c-4a2d-9daa-364b1ed01f56  Bash: rm -rf build && make migrate
reply     codex   billing-api  25m   d83899a0-fb13-4b5f-a98f-dbe0f3887648  Migration is written. Should it ba…
plan      claude  docs-site    3h    8eecdd76-be0e-47dc-aa13-8bdc2d053a27  Here's the plan.

Resume one from its project's folder: claude --resume <session>, or codex resume <session>.
--json prints each session's full resume command.
```

That run is on made-up sessions: `python3 tests/demo.py` prints it.

## Install

It's one Python file with no dependencies. Python 3.9 or later, on macOS or Linux.

```
pipx install git+https://github.com/shabash-dev/agents-waiting
```

or

```
uv tool install git+https://github.com/shabash-dev/agents-waiting
```

or just clone it and run `python3 agents_waiting.py`.

## Usage

```
agents-waiting              # waiting sessions active in the last 24 hours
agents-waiting --all        # every session, the working ones too
agents-waiting --since 2h   # only the last 2 hours (30m, 3d, 1w, or all)
agents-waiting --json       # JSON, with each session's full resume command
```

## States

| State | What happened |
|---|---|
| `reply` | The agent finished its turn and is waiting for your next message |
| `question` | Claude Code asked you a question (its AskUserQuestion tool) |
| `plan` | Claude Code wants a yes on its plan |
| `approve?` | A tool call has had no result for a while, which usually means a permission prompt is on screen |
| `stopped` | You interrupted it |
| `working` | It's running (only shown with `--all`) |
| `stalled` | Your last message has had no answer for 10+ minutes, so the session probably closed or crashed (only with `--all`) |

`approve?` has a question mark because it's a guess. Neither tool writes "waiting for permission" to its files, so `agents-waiting` looks for a tool call with no result. For Claude Code's Bash tool, it waits until the command's own timeout plus 30 seconds has passed (2 minutes unless the agent set a longer one), because a command can't run past its timeout. Subagents and background commands never count as waiting. Every other tool gets 1 minute, and that includes every Codex tool call, so a long Codex test run can show `approve?` while it's still going.

## Where it reads from

- Claude Code: `~/.claude/projects/<project>/<session>.jsonl` (or under `$CLAUDE_CONFIG_DIR`)
- Codex: `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl` (or under `$CODEX_HOME`)

For each session it reads the end of the file and looks at the last thing that happened. Subagents' sessions are skipped, since you never answer those yourself.

It only reads these files. It writes nothing, and nothing is sent anywhere: it's about 450 lines that import nothing beyond Python's standard library, and none of them touch the network.

## Tests

```
python3 -m unittest discover -s tests
```

The tests run on synthetic session files built in `tests/fixtures.py`, in the same shapes Claude Code and Codex write.

## License

MIT

---

I'm building Shabash, a free git client for coding agents on the Mac: one list of every Claude Code, Codex and Cursor chat, waiting ones first, a checklist per task and your team's standards on every agent. https://shaba.sh/?utm_source=github&utm_medium=e2&utm_campaign=agents-waiting
