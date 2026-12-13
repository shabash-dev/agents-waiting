import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import agents_waiting as aw  # noqa: E402
from fixtures import Claude, Codex  # noqa: E402

NOW = time.time()


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.claude_home = Path(tmp.name) / "claude"
        self.codex_home = Path(tmp.name) / "codex"
        self.claude_home.mkdir()
        self.codex_home.mkdir()

    def claude(self, build, ago=600, cwd="/work/shop"):
        c = build(Claude(cwd, NOW - ago))
        c.save(self.claude_home)
        found = aw.claude_sessions(self.claude_home, None, NOW)
        self.assertEqual(len(found), 1)
        return found[0]

    def codex(self, build, ago=600, cwd="/work/api", **kw):
        c = build(Codex(cwd, NOW - ago, **kw))
        c.save(self.codex_home)
        found = aw.codex_sessions(self.codex_home, None, NOW)
        return found[0] if found else None

    def run_cli(self, *args):
        out = io.StringIO()
        env = {"CLAUDE_CONFIG_DIR": str(self.claude_home), "CODEX_HOME": str(self.codex_home), "COLUMNS": "120"}
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out):
            code = aw.main(list(args))
        self.assertEqual(code, 0)
        return out.getvalue()


class ClaudeStates(Base):
    def test_finished_turn_is_waiting(self):
        s = self.claude(lambda c: c.prompt("fix the build").say("Fixed. Want me to push?"))
        self.assertEqual(s.state, "reply")
        self.assertTrue(s.waiting)
        self.assertEqual(s.last_message, "Fixed. Want me to push?")
        self.assertEqual(s.project, "shop")
        self.assertEqual(s.cwd, "/work/shop")

    def test_new_prompt_is_working(self):
        s = self.claude(lambda c: c.prompt("a").say("done").prompt("now b"), ago=5)
        self.assertEqual(s.state, "working")
        self.assertFalse(s.waiting)

    def test_old_unanswered_prompt_is_stalled(self):
        s = self.claude(lambda c: c.prompt("a").say("done").prompt("now b"), ago=3600)
        self.assertEqual(s.state, "stalled")
        self.assertFalse(s.waiting)

    def test_thinking_is_working(self):
        s = self.claude(lambda c: c.prompt("a").think(), ago=5)
        self.assertEqual(s.state, "working")

    def test_tool_result_back_is_working(self):
        s = self.claude(lambda c: c.prompt("a").tool("Read", "t1").result("t1"), ago=5)
        self.assertEqual(s.state, "working")

    def test_fresh_tool_call_is_working(self):
        s = self.claude(lambda c: c.prompt("a").tool("Edit", "t1"), ago=10)
        self.assertEqual(s.state, "working")

    def test_old_tool_call_is_a_permission_prompt(self):
        s = self.claude(lambda c: c.prompt("a").tool("Edit", "t1"), ago=120)
        self.assertEqual(s.state, "approve?")
        self.assertTrue(s.waiting)

    def test_bash_within_its_timeout_is_working(self):
        s = self.claude(lambda c: c.prompt("a").tool("Bash", "t1", timeout=600000), ago=300)
        self.assertEqual(s.state, "working")

    def test_bash_past_its_timeout_is_a_permission_prompt(self):
        s = self.claude(lambda c: c.prompt("a").tool("Bash", "t1", timeout=60000, command="make deploy"), ago=300)
        self.assertEqual(s.state, "approve?")
        self.assertEqual(s.last_message, "Bash: make deploy")

    def test_bash_default_timeout(self):
        self.assertEqual(self.claude(lambda c: c.prompt("a").tool("Bash", "t1"), ago=100).state, "working")

    def test_background_and_subagent_tools_are_working(self):
        s = self.claude(lambda c: c.prompt("a").tool("Agent", "t1"), ago=3000)
        self.assertEqual(s.state, "working")

    def test_question_tool(self):
        s = self.claude(lambda c: c.prompt("a").say("One thing first.", stop=None).tool("AskUserQuestion", "t1"),
                        ago=2)
        self.assertEqual(s.state, "question")
        self.assertEqual(s.last_message, "One thing first.")

    def test_question_tool_shows_the_question(self):
        s = self.claude(lambda c: c.prompt("a").tool("AskUserQuestion", "t1",
                                                     questions=[{"question": "Postgres or SQLite?"}]), ago=2)
        self.assertEqual(s.last_message, "Postgres or SQLite?")

    def test_plan_tool(self):
        self.assertEqual(self.claude(lambda c: c.prompt("a").tool("ExitPlanMode", "t1"), ago=2).state, "plan")

    def test_interrupted(self):
        s = self.claude(lambda c: c.prompt("a").tool("Bash", "t1").interrupt(), ago=30)
        self.assertEqual(s.state, "stopped")
        self.assertTrue(s.waiting)

    def test_meta_and_sidechain_records_are_ignored(self):
        s = self.claude(lambda c: c.prompt("a").say("All done.").meta("note").sidechain("sub task"))
        self.assertEqual(s.state, "reply")

    def test_session_id_and_resume_command(self):
        s = self.claude(lambda c: c.prompt("a").say("ok"), cwd="/work/my shop")
        self.assertEqual(s.resume, f"cd '/work/my shop' && claude --resume {s.id}")

    def test_subagent_files_are_skipped(self):
        Claude("/work/shop", NOW - 60).prompt("a").say("ok").save(self.claude_home)
        sub = next(self.claude_home.glob("projects/*/*.jsonl"))
        nested = sub.parent / sub.stem / "subagents" / "agent-1.jsonl"
        nested.parent.mkdir(parents=True)
        nested.write_text(sub.read_text())
        self.assertEqual(len(aw.claude_sessions(self.claude_home, None, NOW)), 1)

    def test_bad_lines_are_skipped(self):
        path = Claude("/work/shop", NOW - 60).prompt("a").say("ok").save(self.claude_home)
        with path.open("a") as fh:
            fh.write("{not json\n")
        self.assertEqual(aw.claude_sessions(self.claude_home, None, NOW)[0].state, "reply")

    def test_reads_further_back_when_the_tail_has_no_messages(self):
        path = Claude("/work/shop", NOW - 60).prompt("a").say("ok").save(self.claude_home)
        with path.open("a") as fh:
            for _ in range(50):
                fh.write(json.dumps({"type": "noise", "pad": "x" * 100}) + "\n")
        with mock.patch.object(aw, "TAIL_BYTES", 1000):
            self.assertEqual(aw.claude_sessions(self.claude_home, None, NOW)[0].state, "reply")

    def test_since_skips_old_files(self):
        Claude("/work/shop", NOW - 7200).prompt("a").say("ok").save(self.claude_home)
        self.assertEqual(aw.claude_sessions(self.claude_home, NOW - 3600, NOW), [])


class CodexStates(Base):
    def test_complete_is_waiting(self):
        s = self.codex(lambda c: c.start("add a test").say("Added it.").complete("Added it. Run it?"))
        self.assertEqual(s.state, "reply")
        self.assertEqual(s.last_message, "Added it. Run it?")
        self.assertEqual(s.project, "api")
        self.assertTrue(s.resume.endswith(f"codex resume {s.id}"))

    def test_started_is_working(self):
        self.assertEqual(self.codex(lambda c: c.start("go"), ago=5).state, "working")

    def test_started_long_ago_is_stalled(self):
        self.assertEqual(self.codex(lambda c: c.start("go"), ago=3600).state, "stalled")

    def test_pending_call(self):
        self.assertEqual(self.codex(lambda c: c.start("go").call("c1"), ago=5).state, "working")
        self.setUp()
        self.assertEqual(self.codex(lambda c: c.start("go").call("c1"), ago=300).state, "approve?")

    def test_call_with_output_is_working(self):
        self.assertEqual(self.codex(lambda c: c.start("go").call("c1").output("c1"), ago=5).state, "working")

    def test_aborted(self):
        self.assertEqual(self.codex(lambda c: c.start("go").abort()).state, "stopped")

    def test_subagents_are_skipped(self):
        self.assertIsNone(self.codex(lambda c: c.start("go").complete("ok"), subagent=True))

    def test_session_with_no_turns_is_skipped(self):
        self.assertIsNone(self.codex(lambda c: c))


class Cli(Base):
    def fill(self):
        Claude("/work/shop", NOW - 240).prompt("a").say("Tests pass. Open the PR?").save(self.claude_home)
        Claude("/work/blog", NOW - 3).prompt("a").tool("Read", "t1").save(self.claude_home)
        Codex("/work/api", NOW - 900).start("go").complete("Migration written. Run it on staging?").save(
            self.codex_home)
        Claude("/work/legacy", NOW - 5 * 86400).prompt("a").say("bye").save(self.claude_home)

    def test_default_shows_waiting_only(self):
        self.fill()
        out = self.run_cli()
        self.assertIn("2 of 3 sessions active in the last 24h are waiting for you.", out)
        self.assertIn("shop", out)
        self.assertIn("api", out)
        self.assertNotIn("blog", out)
        self.assertNotIn("legacy", out)
        self.assertLess(out.index("shop"), out.index("api"))  # most recent first

    def test_all(self):
        self.fill()
        out = self.run_cli("--all")
        self.assertIn("blog", out)
        self.assertLess(out.index("api"), out.index("blog"))  # waiting ones first

    def test_since(self):
        self.fill()
        self.assertIn("1 of 2 sessions active in the last 10m", self.run_cli("--since", "10m"))
        self.assertIn("3 of 4 sessions active ever", self.run_cli("--since", "all"))

    def test_json(self):
        self.fill()
        rows = json.loads(self.run_cli("--json"))
        self.assertEqual([r["project"] for r in rows], ["shop", "api"])
        self.assertTrue(all(r["waiting"] for r in rows))
        self.assertEqual(rows[1]["resume"], f"cd /work/api && codex resume {rows[1]['id']}")
        self.assertTrue(rows[0]["last_activity"].endswith("+00:00"))

    def test_empty(self):
        self.assertIn("0 of 0 sessions", self.run_cli())

    def test_bad_since(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            aw.main(["--since", "soon"])

    def test_long_messages_are_cut_to_the_terminal(self):
        Claude("/work/shop", NOW - 60).prompt("a").say("word " * 100).save(self.claude_home)
        for line in self.run_cli().splitlines():
            self.assertLessEqual(len(line), 120)


if __name__ == "__main__":
    unittest.main()
