---
name: codex-dual-wield
description: >-
  Coordinate dual-wield workflows between Antigravity and the local OpenAI Codex
  CLI via the codex-bridge MCP server (@anhnguyen0905/codex-mcp), including
  zero-quota history inspection and resuming existing Codex sessions.
---

# Codex Dual-Wield Workflow

Use this skill when the user wants Antigravity to collaborate with, inspect, or
resume work from the local OpenAI Codex CLI (`codex`).

## 1. Zero-Quota Inspection (Safe Even When Codex Quota Is Exhausted)

- **Health & auth mode**: Call `codex_health` with `deep: false` to check local
  Codex CLI version and login status (`chatgpt` vs `apikey`). Do not pass
  `deep: true` when quota is exhausted or behind high-latency proxies.
- **Session discovery**: Call `codex_sessions` with `cwd` set to the active
  workspace root to discover local Codex thread UUIDs and last activity times.
- **Reading prior conversation history**: To summarize or continue past Codex
  conversations without spending Codex quota, read `~/.codex/state_5.sqlite`
  (table `threads`, filtered by `cwd` and excluding `source LIKE '%subagent%'`)
  in read-only mode (`mode=ro`) and parse the thread's latest `rollout_path`
  JSONL file (`type == "response_item"` and `payload.type == "message"` with
  `role` in `user`/`assistant`, plus `task_complete` errors).

## 2. Delegating Tasks to Codex via MCP

Only call these tools when the user explicitly asks to invoke Codex:

- **Continue an existing Codex thread**: Call `codex_continue` with
  `sessionId`, `cwd`, and `prompt`.
- **Start a fresh implementation task**: Call `codex_execute` with `cwd`,
  `prompt`, `sandbox: "workspace-write"`, and optional `verifyCommand`.
- **Cross-model code review**: Call `codex_review` with `cwd` (runs in
  `read-only` sandbox).

### ChatGPT Auth Caveats

- When `authMode` is `"chatgpt"`, **do not** pass custom `model` overrides;
  steer with `reasoningEffort` (`low`, `medium`, `high`).
- Behind a VPN/proxy, a single turn can take 30s+; use generous `timeoutMs`
  (or keep the tool default).
