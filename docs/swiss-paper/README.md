# Swiss Paper pilot

The client reference branch is design/swiss-paper based on dev. Review it separately from the ops/swiss-paper-codex control-plane branch. Neither branch changes production screens. The issue series starts with [human prerequisites](issues/00.md) and [a small token and button pilot](issues/01.md).

## Prepare

1. Review both branches. Integrate the client references into dev and install the reviewed control plane in the normal checkout before dispatch. Run control-plane commands from the parent talent-scout checkout. Never start the service in a temporary worktree.
2. Verify the client and egress images exist with `ops/sandbox tags client egress`. Build missing images with `ops/sandbox build client egress` and build the worker with `ops/sandbox build codex`. The worker image derives from the client image. Inspect the two additions to the shared egress allowlist before rollout.
3. Log in from WSL. A separate CLI session may use the same ChatGPT account and shares its plan quota. Never copy the desktop login, paste device codes into issues or commit secrets.

```bash
cd ~/projects/talent-scout
mkdir -p -m 700 ops/env/codex-worker
export CODEX_HOME="$PWD/ops/env/codex-worker"
npx --yes @openai/codex@0.180.0 -c 'cli_auth_credentials_store="file"' login --device-auth
npx --yes @openai/codex@0.180.0 -c 'cli_auth_credentials_store="file"' login status
unset CODEX_HOME
```

For secret_store creds, use the existing import procedure for codex-chatgpt and remove the plaintext after verification. Each worker receives a temporary copy of auth.json. A refreshed session is discarded at exit. Repeat login if it expires. Only run trusted client nodes. Processes inside the agent container can access its login. `codex_model` and `codex_effort` in ops/tiers.yaml pin the model; a run refuses to start without them. The budget ledger reserves the full task allowance as an estimate. This does not measure ChatGPT quota or impose a dollar cap on the subscription. When the plan refuses a run for its usage limit, only Codex pauses and that run counts as nothing.

Codex keeps its workspace-write sandbox with network access on, because a dev server cannot listen on localhost without it. The Podman container and its egress allowlist stay the wall. Apps, plugins and analytics are off, so the worker never sees the connectors of the ChatGPT account. It never asks for approval, and its .git is read-only: the runner commits its changes with Codex as the author.

## Queue and inspect

1. Run `ops/swiss-issues` to validate the local sequence. The dry run uses placeholder numbers. `ops/swiss-issues --publish` requires the agent identity with Issues write access to aangwijaya/talent-scout-client. It reuses exact titles across open and closed issues and resolves blockers to real numbers. Check any partially published records. No run label is added.
2. Complete prerequisite 00. Set codex_enabled to true in ops/tiers.yaml when ready, reload the service through its usual deployment path and add run to pilot 01 only. Use the existing human-login dispatch policy. Restore false to stop new Codex dispatches. Existing stop controls still apply.
3. Verify the handoff, CI, Claude's review and Claude's verdict. If either is unavailable, require review before merging. The runner holds the PR for human approval. Independently reproduce screenshots locally on the PR commit using the commands in client DESIGN.md. Compare all three widths and record the visual decision in the PR. Prototype data only. Images in ignored test-results are local to the clone. The verifier looks at its own screenshots in the sandbox; the runner does not upload them.
4. Codex audits the design once, after the last node of the series, to save the ChatGPT plan's quota. The client docs/design-refs/swiss-paper/HANDOFF.md lists what it needs: changed routes, fixture instructions, screenshots and known deviations. The control plane owns the fixes and the merge.
5. Merge into dev only after approval. Reconcile and select the next unblocked node. Keep the normal release gate for main.
