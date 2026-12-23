import contextlib
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import codex_worker as worker
import creds


class CodexWorker(unittest.TestCase):
    def setUp(self):
        self.node = SimpleNamespace(agent="codex", repo="client", block={})
        self.cfg = {"codex_enabled": "true"}

    def test_only_explicit_client_opt_in(self):
        self.assertFalse(worker.eligible(self.node, {}))
        self.assertTrue(worker.eligible(self.node, self.cfg))
        self.node.repo = "server"
        self.assertFalse(worker.eligible(self.node, self.cfg))

    def test_roles_and_visual_hold(self):
        self.assertEqual(worker.roles(self.node, self.cfg), ("claude", "opencode"))
        self.assertTrue(worker.visual_hold(self.node))
        self.node.agent = "claude"
        self.assertEqual(worker.roles(self.node, self.cfg), ("opencode", "claude"))
        self.assertFalse(worker.visual_hold(self.node))
        self.node.block["visual"] = "required"
        self.assertTrue(worker.visual_hold(self.node))

    def test_prompt_on_stdin(self):
        command = worker.command(self.cfg, "/tmp/handoff")
        self.assertEqual(command[-1], "-")
        self.assertIn("workspace-write", command)
        self.assertIn("--ephemeral", command)
        with self.assertRaises(ValueError):
            worker.command({}, "/tmp/handoff")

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
