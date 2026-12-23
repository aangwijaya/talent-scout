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
        # Another vendor built it, so Claude may do both, in separate sessions. OpenCode's small model missed
        # what a user sees: uneven buttons, a menu left open behind a dialog (client#165, client#166).
        return "claude", "claude"
    return ("claude" if node.repo == "server" else "opencode"), cfg.get("verifier_agent", "claude")

def verifier_cfg(node, cfg):
    if node.agent != "codex":
        return cfg
    return {**cfg, "claude_model": cfg["codex_verifier_model"], "claude_effort": cfg["codex_verifier_effort"]}

def visual_hold(node):
    return node.agent == "codex" or (node.block or {}).get("visual") == "required"

# Written next to the temporary login. The Podman container is the wall (ADR 0002): its only way out is the
# egress allowlist, so Codex's own sandbox must not also block the network. Without it a dev server cannot
# even listen on localhost (EPERM), which Playwright, the visual comparison and gh all need.
# Nobody can answer an approval prompt in an unattended run, hence "never".
# Apps and plugins would hand the worker the connectors of the human's ChatGPT account. They and analytics
# also call hosts the proxy refuses, which would fill every handoff with refusals.
# HOME is read-only to Codex's own sandbox; tools that keep config (wrangler) get a place in /tmp.
CONFIG = """\
forced_login_method = "chatgpt"
cli_auth_credentials_store = "file"
approval_policy = "never"

[analytics]
enabled = false

[features]
apps = false
plugins = false

[sandbox_workspace_write]
network_access = true

[shell_environment_policy]
inherit = "all"
ignore_default_excludes = true

[shell_environment_policy.set]
XDG_CONFIG_HOME = "/tmp/xdg/config"
"""

def command(cfg, handoff):
    if cfg.get("codex_enabled") != "true":
        raise ValueError("Codex worker disabled")
    if not cfg.get("codex_model") or not cfg.get("codex_effort"):
        raise ValueError("Set codex_model and codex_effort in ops/tiers.yaml")
    return ["codex", "exec", "--json", "--strict-config", "--ephemeral", "--sandbox", "workspace-write",
            "--add-dir", str(handoff), "--model", cfg["codex_model"], "--effort", cfg["codex_effort"], "-"]

def read_events(lines, seen, log):
    """Log `codex exec --json` events readably, keep the reply text and the error that ended the turn."""
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            event = None
        if not isinstance(event, dict):
            log.write(line + "\n")
            continue
        kind, item = event.get("type"), event.get("item") or {}
        if kind == "item.completed" and item.get("type") == "agent_message":
            seen["text"].append(item.get("text", ""))
            log.write(item.get("text", "") + "\n")
        elif kind == "item.completed" and item.get("type") == "command_execution":
            log.write(f"→ {item.get('command')} [exit {item.get('exit_code')}]\n")
        elif kind == "item.completed" and item.get("type") == "file_change":
            log.write("→ edit " + ", ".join(str(c.get("path")) for c in item.get("changes") or []) + "\n")
        elif kind == "item.completed" and item.get("type") == "error":  # a warning; the turn goes on
            log.write(f"WARNING {item.get('message')}\n")
        elif kind in ("error", "turn.failed"):
            seen["error"] = (event.get("error") or event).get("message") or "no detail"
            log.write(f"ERROR {seen['error']}\n")
        elif kind == "turn.completed":
            seen.pop("error", None)  # it reconnected and finished
            usage = event.get("usage") or {}
            log.write(f"tokens: {usage.get('input_tokens', 0)} in, {usage.get('output_tokens', 0)} out\n")
    log.flush()

def failure(seen, code):
    if seen.get("error"):
        return f"codex: {seen['error'][:300]}"
    return f"codex exited {code}. Check the dedicated login, egress and the sandbox log." if code else None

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
    (home / "config.toml").write_text(CONFIG)
    return home
