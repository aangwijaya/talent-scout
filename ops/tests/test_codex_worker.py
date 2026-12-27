import contextlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import tomllib
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import codex_worker as worker
import container
import creds
import fakes
import lib
from test_budget import load_run

LIMIT = "You've hit your usage limit. Upgrade to Pro or try again later."
LOGIN = '{"auth_mode":"chatgpt","tokens":{"access_token":"fake"}}'


def setUpModule():
    fakes.sandbox_for_tests(tempfile.mkdtemp(prefix="ops-sandbox-"))


def message(text):
    return {"type": "item.completed", "item": {"type": "agent_message", "text": text}}


class CodexWorker(unittest.TestCase):
    def setUp(self):
        self.node = SimpleNamespace(agent="codex", repo="client", block={})
        self.cfg = {"codex_enabled": "true", "codex_model": "gpt-6.2-sol", "codex_effort": "medium"}

    def test_only_explicit_client_opt_in(self):
        self.assertFalse(worker.eligible(self.node, {}))
        self.assertTrue(worker.eligible(self.node, self.cfg))
        self.node.repo = "server"
        self.assertFalse(worker.eligible(self.node, self.cfg))

    def test_roles_and_visual_hold(self):
        self.assertEqual(worker.roles(self.node, self.cfg), ("claude", "claude"))
        self.assertTrue(worker.visual_hold(self.node))
        self.node.agent = "claude"
        self.assertEqual(worker.roles(self.node, self.cfg), ("opencode", "claude"))
        self.assertFalse(worker.visual_hold(self.node))
        self.node.block["visual"] = "required"
        self.assertTrue(worker.visual_hold(self.node))

    def test_the_brief_says_visual_approval_is_not_needs_human(self):
        # client#165: Codex stopped with needs_human for the approval, so its rework was never pushed.
        prompt = (lib.OPS / "prompts" / "worker.md").read_text()
        self.assertRegex(prompt, r"visual approval[^\n]+never a reason for `needs_human`[^\n]+STATUS: done")

    def test_prompt_on_stdin(self):
        command = worker.command(self.cfg, "/tmp/handoff")
        self.assertEqual(command[-1], "-")
        self.assertIn("workspace-write", command)
        self.assertIn("--ephemeral", command)
        with self.assertRaises(ValueError):
            worker.command({}, "/tmp/handoff")

    def test_model_and_effort_are_always_named(self):
        command = worker.command(self.cfg, "/tmp/handoff")
        self.assertEqual(command[command.index("--model") + 1], "gpt-6.2-sol")
        self.assertEqual(command[command.index("--effort") + 1], "medium")
        self.assertIn("--json", command)
        self.assertIn("--strict-config", command)
        # An account default can change under us; without a pinned model nothing starts.
        with self.assertRaises(ValueError):
            worker.command({"codex_enabled": "true"}, "/tmp/handoff")

    def test_the_repo_config_pins_a_model_for_client_nodes_only(self):
        cfg = lib.config()
        self.assertEqual((cfg["codex_model"], cfg["codex_effort"]), ("gpt-6.2-sol", "medium"))
        self.assertTrue(worker.eligible(self.node, cfg))
        self.node.repo = "server"
        self.assertFalse(worker.eligible(self.node, cfg))

    def test_config_allows_local_servers_and_never_waits_for_an_approval(self):
        with contextlib.ExitStack() as stack, patch.object(creds, "read", return_value=LOGIN):
            config = tomllib.loads((worker.login(stack, self.cfg) / "config.toml").read_text())
        self.assertTrue(config["sandbox_workspace_write"]["network_access"])
        self.assertEqual(config["approval_policy"], "never")
        # The worker must never reach the connectors of the human's ChatGPT account.
        self.assertEqual((config["features"]["apps"], config["features"]["plugins"]), (False, False))
        self.assertFalse(config["analytics"]["enabled"])
        self.assertTrue(config["shell_environment_policy"]["set"]["XDG_CONFIG_HOME"].startswith("/tmp/"))
        self.assertEqual(config["forced_login_method"], "chatgpt")
        self.assertEqual(config["cli_auth_credentials_store"], "file")

    def test_temporary_login(self):
        with contextlib.ExitStack() as stack:
            with patch.object(creds, "read", return_value='{"auth_mode":"chatgpt","tokens":{"access_token":"fake"}}'):
                auth = worker.login(stack, self.cfg) / "auth.json"
                self.assertEqual(auth.stat().st_mode & 0o777, 0o600)
        self.assertFalse(auth.exists())

    def test_reject_unrelated_credentials(self):
        for data in ['{}', 'invalid', '{"OPENAI_API_KEY":"dummy"}', '{"auth_mode":"chatgpt","tokens":{}}']:
            with contextlib.ExitStack() as stack, patch.object(creds, "read", return_value=data):
                with self.assertRaises(creds.SecretMissing):
                    worker.login(stack, self.cfg)


class Verifier(unittest.TestCase):
    """ops/run verifies a Codex node with the pinned Claude model, and looks at the pages of a UI node."""

    def verify(self, agent, visual=None, reply=None):
        run = load_run()
        calls, comments = [], []
        report = {"verdict": "merge", "criteria": "1/1 met", "high": [], "gaps": ["UI: Reject is 40px, Shortlist 44px", "guard"],
                  "summary": "ok", **(reply or {})}
        def fake_agent(who, prompt, wt, cfg, read_only=False, verify=False):
            calls.append((who, prompt, cfg, verify))
            return 0, "```json\n" + json.dumps(report) + "\n```"
        run.run_agent = fake_agent
        run.audit = lambda *a, **k: None
        run.gh = lambda *a: comments.append(a[-1]) or ""
        with tempfile.TemporaryDirectory() as tmp:
            wt = fakes.git_worktree(tmp, "client-9")
            block = {"visual": visual} if visual else {}
            node = SimpleNamespace(agent=agent, repo="client", number=9, id="client#9", body="b", block=block)
            with patch.object(run, "base_ref", return_value="origin/main"), \
                    patch.object(run.budget, "allowance", return_value=6):
                run.verify(node, wt, lib.config(), [])
        return calls[0], comments[0]

    def test_a_codex_node_is_verified_by_the_pinned_claude_model(self):
        (who, prompt, cfg, verify), _ = self.verify("codex")
        self.assertEqual((who, verify), ("claude", True))
        self.assertEqual((cfg["claude_model"], cfg["claude_effort"]), ("claude-opus-5-6", "medium"))
        self.assertIn("## UI node", prompt)

    def test_other_nodes_keep_their_verifier_and_model(self):
        (who, prompt, cfg, _), _ = self.verify("claude")
        self.assertEqual((who, cfg["claude_model"]), (lib.config()["verifier_agent"], lib.config()["claude_model"]))
        self.assertNotIn("## UI node", prompt)
        (_, prompt, _, _), _ = self.verify("claude", visual="required")
        self.assertIn("## UI node", prompt)

    def test_ui_findings_are_not_called_test_gaps(self):
        _, comment = self.verify("codex")
        self.assertIn("- UI: Reject is 40px", comment)
        self.assertIn("- test gap: guard", comment)


class Events(unittest.TestCase):
    def read(self, *events):
        seen, log = {"cost": 0.0, "text": []}, io.StringIO()
        worker.read_events([e if isinstance(e, str) else json.dumps(e) for e in events], seen, log)
        return seen, log.getvalue()

    def test_reply_and_readable_log(self):
        seen, log = self.read(
            message("Looking"),
            {"type": "item.completed", "item": {"type": "command_execution", "command": "pnpm test", "exit_code": 1}},
            {"type": "item.completed", "item": {"type": "file_change", "changes": [{"path": "src/app.css"}]}},
            message("Done"), {"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 2}})
        self.assertEqual(seen["text"], ["Looking", "Done"])
        self.assertIn("pnpm test [exit 1]", log)
        self.assertIn("src/app.css", log)
        self.assertIn("10 in, 2 out", log)
        self.assertIsNone(worker.failure(seen, 0))

    def test_a_failed_turn_keeps_its_message(self):
        seen, _ = self.read({"type": "error", "message": "no such model"},
                            {"type": "turn.failed", "error": {"message": "no such model"}})
        self.assertEqual(worker.failure(seen, 1), "codex: no such model")

    def test_an_error_it_recovered_from_and_a_warning_are_not_failures(self):
        seen, _ = self.read({"type": "error", "message": "Reconnecting... 1/5"},
                            {"type": "item.completed", "item": {"type": "error", "message": "fallback metadata"}},
                            {"type": "turn.completed", "usage": {}})
        self.assertIsNone(worker.failure(seen, 0))

    def test_usage_goes_to_the_ledger_under_its_own_names(self):
        command = {"type": "item.completed", "item": {"type": "command_execution", "command": "ls", "exit_code": 0}}
        turn = lambda n: {"type": "turn.completed", "usage": {"input_tokens": n, "cached_input_tokens": n - 1,
                                                              "output_tokens": 2, "reasoning_output_tokens": 1}}
        seen, log = self.read(command, turn(10), command, turn(30))
        # Each turn reports the run's total, so the last one counts and they are not added up.
        self.assertEqual(seen["usage"], {"commands": 2, "tokens_in": 30, "tokens_cached": 29, "tokens_out": 2,
                                         "tokens_reasoning": 1})
        self.assertIn("30 in (29 cached), 2 out", log)

    def test_missing_usage_stays_unknown(self):
        seen, _ = self.read({"type": "turn.completed", "usage": {"input_tokens": 5, "output_tokens": None}})
        self.assertEqual(seen["usage"], {"tokens_in": 5})
        self.assertEqual(self.read({"type": "turn.completed"})[0]["usage"], {})

    def test_an_exit_without_a_message_still_fails(self):
        seen, _ = self.read("not json", "[1]")
        self.assertIn("exited 1", worker.failure(seen, 1))


class Total(unittest.TestCase):
    def attempt(self, node="client#189", agent="codex", **fields):
        return {"event": "attempt", "node": node, "agent": agent, **fields}

    def test_every_attempt_counts_also_before_a_rearm(self):
        records = [self.attempt(tokens_in=8_275_878, tokens_out=18_477, commands=91),
                   {"event": "rearmed", "node": "client#189"},
                   self.attempt(tokens_in=18_012_573, tokens_cached=17_000_000, tokens_out=52_241, commands=113),
                   self.attempt(stopped="time budget spent"),
                   self.attempt(node="client#190", tokens_in=1), self.attempt(agent="claude"),
                   {"event": "review.run", "node": "client#189", "agent": "claude"}]
        total = worker.total(records, "client#189")
        self.assertEqual((total["attempts"], total["measured"], total["commands"]), (3, 2, 204))
        self.assertEqual((total["tokens_in"], total["tokens_out"]), (26_288_451, 70_718))
        self.assertEqual(worker.total_text(total), "Codex so far: 3 attempts, 26.3M tokens in (17.0M cached), 71k out; "
                                                   "1 of them without a token count.")

    def test_old_records_and_other_agents(self):
        self.assertIn("tokens not recorded", worker.total_text(worker.total([self.attempt(cost_usd=6)], "client#189")))
        self.assertEqual(worker.total_text(worker.total([self.attempt(agent="claude")], "client#189")), "")


class RunCodex(unittest.TestCase):
    """ops/run with a fake codex in the fake sandbox."""

    def run_codex(self, events, code=0, script=""):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "bin").mkdir()
        fake = root / "bin" / "codex"
        lines = "\n".join(json.dumps(e) for e in events)
        fake.write_text(f"#!/bin/sh\ncat > '{root}/prompt'\n{script}\ncat <<'EOF'\n{lines}\nEOF\nexit {code}\n")
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        self.run = load_run()
        self.run.STATE, self.run.HANDOFF_DIR = root, root / "handoff"
        self.wt, self.prompt = fakes.git_worktree(root / "repos", "client-9"), root / "prompt"
        cfg = {"timeout_min": 1, "budget_usd": 6, "codex_enabled": "true", "codex_model": "m", "codex_effort": "medium"}
        with patch.dict(os.environ, PATH=f"{root / 'bin'}:{os.environ['PATH']}"), \
                patch.object(creds, "read", return_value=LOGIN):
            return self.run.run_agent("codex", "p", self.wt, cfg)

    def test_claude_gets_no_opencode_login_and_no_background_tasks(self):
        # Mounting it made podman create ~/.config as root, so wrangler could not write there and the
        # verifier of client#167 could not run `pnpm test`.
        for agent, expected in (("claude", False), ("opencode", True)):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "bin").mkdir()
                fake = root / "bin" / agent
                fake.write_text("#!/bin/sh\ncat > /dev/null\necho ok\n")
                fake.chmod(0o755)
                run = load_run()
                run.STATE, run.HANDOFF_DIR = root, root / "handoff"
                wt = fakes.git_worktree(root / "repos", "client-9")
                cfg = {**lib.config(), "timeout_min": 1}
                with patch.dict(os.environ, PATH=f"{root / 'bin'}:{os.environ['PATH']}"), \
                        patch.object(run.container, "env_file", wraps=run.container.env_file) as env, \
                        patch.object(run.container, "podman_argv", wraps=run.container.podman_argv) as argv:
                    run.run_agent(agent, "p", wt, cfg, read_only=True)
                # A background server keeps `claude -p` open until the time runs out (client#170).
                no_background = env.call_args.args[0].get("CLAUDE_CODE_DISABLE_BACKGROUND_TASKS")
                self.assertEqual(no_background, "1" if agent == "claude" else None, agent)
                mounts = " ".join(str(source) for call in argv.call_args_list for source, _ in call.kwargs.get("mounts", ()))
                self.assertEqual("opencode" in mounts, expected, agent)

    def test_a_usage_limit_pauses_codex_and_costs_nothing(self):
        failed = [{"type": "error", "message": LIMIT}, {"type": "turn.failed", "error": {"message": LIMIT}}]
        with self.assertRaisesRegex(Exception, "hit your usage limit") as caught:
            self.run_codex(failed, code=1)
        self.assertEqual(type(caught.exception).__name__, "QuotaHit")
        # An hourly retry against a spent plan must not use up the day's budget for the other agents.
        self.assertEqual(self.run.LAST_COST, 0.0)

    def test_another_failure_stops_the_node_with_its_message(self):
        with self.assertRaisesRegex(Exception, "no such model") as caught:
            self.run_codex([{"type": "turn.failed", "error": {"message": "no such model"}}], code=1)
        self.assertEqual(type(caught.exception).__name__, "Stop")
        self.assertEqual(self.run.LAST_COST, 6.0)
        # What it was asked to use is known; its tokens are not, and are not written down as zero.
        self.assertEqual(self.run.LAST_USAGE, {"model": "m", "effort": "medium", "commands": 0})

    def test_talk_about_rate_limits_is_not_a_quota(self):
        code, text = self.run_codex([message("I handled the 429 rate limit state"), {"type": "turn.completed", "usage": {}}])
        self.assertEqual((code, text), (0, "I handled the 429 rate limit state"))

    def test_a_run_keeps_its_model_and_tokens(self):
        self.run_codex([message("done"), {"type": "turn.completed", "usage": {"input_tokens": 7, "output_tokens": 3}}])
        self.assertEqual(self.run.LAST_USAGE, {"model": "m", "effort": "medium", "commands": 0, "tokens_in": 7, "tokens_out": 3})

    def test_only_codex_gets_the_quota_rules_and_they_keep_the_full_suites(self):
        self.assertRegex(worker.BRIEF, r"run each full suite the repo asks for once, `pnpm test:e2e` included")
        self.assertIn("last full run must be on the code you hand over", worker.BRIEF)
        self.run_codex([message("done"), {"type": "turn.completed", "usage": {}}])
        self.assertTrue(self.prompt.read_text().startswith("p" + worker.BRIEF))
        self.assertNotIn("quota is spent", (lib.OPS / "prompts" / "worker.md").read_text())

    def test_changes_come_back_as_a_commit(self):
        self.run_codex([message("done"), {"type": "turn.completed", "usage": {}}], script="echo new > new.txt")
        self.assertEqual((self.wt / "new.txt").read_text(), "new\n")
        author = subprocess.run(["git", "log", "-1", "--format=%an"], cwd=self.wt, capture_output=True, text=True).stdout
        self.assertEqual(author.strip(), "Codex")


if __name__ == "__main__":
    unittest.main()
