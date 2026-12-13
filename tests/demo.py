"""Print a run of agents-waiting on made-up sessions, the one shown in the README.

    python3 tests/demo.py [--all]
"""

import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import agents_waiting  # noqa: E402
from fixtures import Claude, Codex  # noqa: E402

now = time.time()
with tempfile.TemporaryDirectory() as tmp:
    claude, codex = Path(tmp) / "claude", Path(tmp) / "codex"
    Claude("/Users/me/code/checkout", now - 40).prompt("fix the flaky cart test").tool("Bash", "t1").result("t1").say(
        "Found it: the test raced the price fetch. Fixed and all 212 pass. Want me to open the PR?").save(claude)
    Claude("/Users/me/code/billing-api", now - 380).prompt("add refunds").tool(
        "Bash", "t1", command="rm -rf build && make migrate").save(claude)
    Codex("/Users/me/code/billing-api", now - 1500).start("write the refunds migration").complete(
        "Migration is written. Should it backfill old orders too, or only new ones?").save(codex)
    Claude("/Users/me/code/docs-site", now - 3 * 3600).prompt("plan the docs move").say(
        "Here's the plan.", stop=None).tool("ExitPlanMode", "t1").save(claude)
    Claude("/Users/me/code/mobile", now - 8).prompt("bump the SDK").tool("Read", "t1").save(claude)
    Codex("/Users/me/code/search", now - 20).start("speed up the index build").call("c1").save(codex)
    os.environ.update(CLAUDE_CONFIG_DIR=str(claude), CODEX_HOME=str(codex), COLUMNS="110")
    agents_waiting.main(sys.argv[1:])
