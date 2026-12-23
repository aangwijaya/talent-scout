"""Opt-in ChatGPT worker. Existing Claude and OpenCode assignments are unchanged."""
import json
from pathlib import Path
import tempfile

import creds

def eligible(node, cfg):
    return node.agent in ("claude", "opencode") or (
        node.repo == "client" and node.agent == "codex" and cfg.get("codex_enabled") == "true"
    )

def roles(node, cfg):
    if node.agent == "codex":
        return "claude", "opencode"
    return ("claude" if node.repo == "server" else "opencode"), cfg.get("verifier_agent", "claude")

def visual_hold(node):
    return node.agent == "codex" or (node.block or {}).get("visual") == "required"

def command(cfg, handoff):
    if cfg.get("codex_enabled") != "true":
        raise ValueError("Codex worker disabled")
    cmd = ["codex", "exec", "--ephemeral", "--sandbox", "workspace-write",
           "--add-dir", str(handoff), "-c", 'forced_login_method="chatgpt"',
           "-c", 'cli_auth_credentials_store="file"']
    if cfg.get("codex_model"):
        cmd.extend(["--model", cfg["codex_model"]])
    return cmd + ["-"]

def login(stack, cfg):
    raw = creds.read("codex-chatgpt", cfg)
    try:
        data = json.loads(raw)
        if (not isinstance(data, dict) or data.get("OPENAI_API_KEY") or
                data.get("auth_mode") != "chatgpt" or not isinstance(data.get("tokens"), dict)
                or not data["tokens"].get("access_token")):
            raise ValueError
    except ValueError:
        raise creds.SecretMissing("Dedicated ChatGPT login required for Codex") from None
    home = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="ts-codex-")))
    auth = home / "auth.json"
    auth.write_text(raw)
    auth.chmod(0o600)
    return home
