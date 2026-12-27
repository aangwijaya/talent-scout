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

# A rework round of client#189 read 18M tokens. Codex sends its context again with every step, and many of its
# steps only looked at the log of a test still running. Added to the brief of Codex runs only.
BRIEF = """
Your plan's quota is spent by every step, because each one sends the whole context again. So:
- While you work, run only the tests that cover what you changed (a file, or Playwright's `-g`).
- When the work is finished, run each full suite the repo asks for once, `pnpm test:e2e` included. If one fails, fix it with the failing tests alone, then run that suite in full once more. The last full run must be on the code you hand over.
- Run a suite in the foreground in one command that waits for it and prints only the end: `pnpm test > /tmp/unit.log 2>&1; code=$?; tail -40 /tmp/unit.log; exit $code`. Give the command enough time. Don't start it in the background and look at its log again and again.
- Don't print whole large files. The HTML design references hold fonts and audio as base64: search for the part you need and cut long lines (`| cut -c1-300`).
- For a rework, start from the newest "Rework" section and the files it names. Read `CLAUDE.md` and `docs/LESSONS.md` as always, and other documents only where an item needs them.
None of this lowers what must pass: the acceptance criteria, the red check and the full suites stay as they are.
"""

def command(cfg, handoff):
    if cfg.get("codex_enabled") != "true":
        raise ValueError("Codex worker disabled")
    if not cfg.get("codex_model") or not cfg.get("codex_effort"):
        raise ValueError("Set codex_model and codex_effort in ops/tiers.yaml")
    return ["codex", "exec", "--json", "--strict-config", "--ephemeral", "--sandbox", "workspace-write",
            "--add-dir", str(handoff), "--model", cfg["codex_model"], "--effort", cfg["codex_effort"], "-"]

# The names in the ledger, and where `turn.completed` reports them. Cached input is part of the input, and
# reasoning is part of the output: never add them up.
TOKENS = {"tokens_in": "input_tokens", "tokens_cached": "cached_input_tokens",
          "tokens_out": "output_tokens", "tokens_reasoning": "reasoning_output_tokens"}

def usage_of(cfg):
    """What the ledger records about one run. The model is the one asked for. Tokens come only when a turn
    completes, so a run that was stopped has none: unknown, not zero."""
    return {"model": cfg["codex_model"], "effort": cfg["codex_effort"], "commands": 0}

def read_events(lines, seen, log):
    """Log `codex exec --json` events readably, keep the reply text, the usage and the error that ended the turn."""
    used = seen.setdefault("usage", {})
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
            used["commands"] = used.get("commands", 0) + 1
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
            # The totals of the whole run so far, so a later turn replaces them.
            used.update({name: usage[key] for name, key in TOKENS.items() if isinstance(usage.get(key), int)})
            cached = f" ({usage['cached_input_tokens']} cached)" if "cached_input_tokens" in usage else ""
            log.write(f"tokens: {usage.get('input_tokens', 0)} in{cached}, {usage.get('output_tokens', 0)} out\n")
    log.flush()

def total(records, node_id):
    """Codex's use on one node over every attempt in the ledger, also those before a re-arm."""
    out = {"attempts": 0, "measured": 0, "commands": 0, **{name: 0 for name in TOKENS}}
    for r in records:
        if r.get("event") != "attempt" or r.get("node") != node_id or r.get("agent") != "codex":
            continue
        out["attempts"] += 1
        out["measured"] += "tokens_in" in r
        for name in ("commands", *TOKENS):
            out[name] += r.get(name) or 0
    return out

def total_text(t):
    """One line for the human, or "" when Codex never ran on the node."""
    if not t["attempts"]:
        return ""
    runs = f"Codex so far: {t['attempts']} attempt{'s' if t['attempts'] != 1 else ''}"
    if not t["measured"]:
        return f"{runs}, tokens not recorded."
    text = (f"{runs}, {t['tokens_in'] / 1e6:.1f}M tokens in ({t['tokens_cached'] / 1e6:.1f}M cached), "
            f"{t['tokens_out'] / 1e3:.0f}k out")
    missing = t["attempts"] - t["measured"]
    return text + (f"; {missing} of them without a token count." if missing else ".")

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
