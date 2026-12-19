# Codex CLI Bridge (Project Plugin)

Toggleable Antigravity plugin scoped to this workspace (`.agents/plugins/codex-bridge/`) that bridges Antigravity to the local OpenAI Codex CLI via `@anhnguyen0905/codex-mcp`.

## Included Components

- **MCP Server (`codex-bridge`)**: Launches `npx -y @anhnguyen0905/codex-mcp` over stdio (no background daemon, no open network ports, no global `npm i -g` required).
- **Skill (`codex-dual-wield`)**: Workflow guidance for inspecting Codex sessions/history without spending quota and delegating/resuming tasks when quota is available.
- **Rules (`rules/AGENTS.md`)**: Guardrails preventing unsolicited quota-consuming Codex calls and enforcing ChatGPT-auth best practices.

## Toggle On / Off

Open this plugin's page in Antigravity **Customizations / Plugins** and toggle it on or off at any time. Disabling the plugin stops the MCP server and removes its rules/skills from active context.
