# Codex CLI Bridge Rules

- Only invoke quota-consuming Codex MCP tools (`codex_execute`, `codex_continue`, `codex_review`, `codex_batch`) when the user explicitly asks to delegate work to Codex.
- Zero-quota inspection tools (`codex_health` with `deep: false`, `codex_sessions`, `codex_metrics`) and read-only local inspection of `~/.codex/state_5.sqlite` / `~/.codex/sessions/` may be used whenever the user asks about Codex status or past Codex conversations.
- When `codex_health` reports `authMode: "chatgpt"`, omit the `model` parameter and steer depth using `reasoningEffort` (`low` / `medium` / `high`) instead.
- Always pass an explicit workspace `cwd` and the minimum required `sandbox` (`read-only` for review/analysis, `workspace-write` for implementation).
