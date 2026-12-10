# SSH Remote MCP for Claude Code, Codex, and Antigravity

[简体中文](README.zh-CN.md)

Use Claude Code, Codex, or Antigravity (`agy`) on your local machine while reading files, editing code, and running Bash on your Linux servers. All three integrations share the same local MCP gateway and select a server with `target`, so you can switch servers in one chat. The local client handles sign-in and model requests.

| Local client | MCP registration | Execution on the selected SSH server |
| --- | --- | --- |
| Claude Code | `claude_ssh` | `"native"` runtime via `claude mcp serve`, or zero-install `"python"` runtime via an ephemeral Python 3 helper streamed over SSH |
| Codex | `codex_ssh` | `"native"` runtime via `codex app-server` and its native patch engine, or zero-install `"python"` runtime via an ephemeral Python 3 helper (PTY sessions, `apply_patch`, image reading) |
| Antigravity (`agy`) | `agy_ssh` | `"python"` runtime via an ephemeral Python 3 helper executing Antigravity-native `read_file`, `write_file`, `edit_file`, `run_command`, and `manage_task` |

## Setup

> **Let an agent configure this for you:** This repository includes an interactive setup & usage skill at [.agents/skills/ssh-remote-mcp/SKILL.md](.agents/skills/ssh-remote-mcp/SKILL.md) (auto-discovered by Codex and Antigravity, and readable by Claude Code). Open this repo in your agent and ask it to set up `ssh-remote-mcp`—it will inspect your local environment, proactively ask for your SSH details, runtime choice (`python` vs `native`), install paths, and client scope, then verify the connection end to end.

1. **Prepare the local machine.** Install Node.js 22 or newer and OpenSSH. Windows uses the system OpenSSH client. Other platforms use `ssh` from `PATH`. Configure an SSH `Host` alias and verify the host key for each server. Confirm `ssh -o BatchMode=yes dev-box true` works with your local key or agent, replacing `dev-box` with your alias.
2. **Prepare the Linux servers.**
   - **Zero-install `"python"` runtime** (supported by Claude Code, Codex, and Antigravity): no extra remote binary is required—only Linux `/bin/bash`, `mktemp`, and `python3` (set `pythonBinary` per target if `python3` is outside `/usr/local/bin:/usr/bin:/bin`, and `realpath` is also checked when `installRoot` is set).
   - **Pre-installed `"native"` runtime** (optional for Claude Code and Codex): create a dedicated directory owned by your SSH account (`installRoot`) and install the official matching-architecture `claude` or `codex` binary inside it (regular executable paths without symlinks). Versions exercised during development: Claude Code 2.1.330, Codex 0.167.0 and 0.170.0.
3. **Create your target list and choose the runtime.** Copy [targets.example.json](examples/targets.example.json) to `targets.json` and replace the example aliases and paths. Runtime selection is controlled strictly by your configuration (never by the agent) and never silently falls back between `"native"` and `"python"`:
   - Set `"runtime"` at top level (`"python"`, `"native"`, or `{ "claude": "native", "codex": "python" }`) and optionally override `"runtime"` per target. You can also pass an optional 4th CLI argument (`native` or `python`) to `gateway.mjs` to override all targets for a dedicated registration.
   - Precedence: CLI 4th arg override > target `runtime` > top-level `runtime` > legacy fallback (`"native"` if `claudeBinary`/`codexBinary` is present). Antigravity (`agy`) always uses `"python"`.
   - For `"native"` targets, configure `installRoot` and `claudeBinary`/`codexBinary`; `projectDir` defaults to `installRoot`. For `"python"` targets, only `projectDir` (or `installRoot`) is required, and `pythonBinary` is optional. Use absolute Linux paths. A single target list can serve all three clients and mix `"native"` and `"python"` targets.
4. **Register the local MCP server.** Replace sample paths with absolute paths on your local machine. Forward slashes work in Windows paths such as `C:/tools/ssh-remote-mcp/targets.json`. If the client cannot find `node` on its `PATH`, set `command` to the absolute Node.js executable path.

| Client | Sample config | Where to register |
| --- | --- | --- |
| Claude Code | [claude.mcp.example.json](examples/claude.mcp.example.json) | Merge the `claude_ssh` entry into `mcpServers` in your project's `.mcp.json`. Open a new chat, approve the server if prompted, and check `/mcp`. |
| Codex | [codex.config.example.toml](examples/codex.config.example.toml) | Merge `[mcp_servers.codex_ssh]` into `~/.codex/config.toml` for your local user, or a trusted project's `.codex/config.toml` for project scope. Open a new chat. |
| Antigravity (`agy`) | [agy.mcp_config.example.json](examples/agy.mcp_config.example.json) | Merge `agy_ssh` into `mcpServers` in `~/.gemini/config/mcp_config.json` (global) or `<workspace>/.agents/mcp_config.json` (project), or run `agy mcp add`. Open a new chat and check `/mcp`. |

The top-level `sshConfig` in `targets.json` defaults to `~/.ssh/config`. You can override it for an individual target. Paths can be absolute, home-relative, or relative to `targets.json`. Use an SSH configuration with no effective `SendEnv` or `SetEnv` entries for these aliases. Restart the local gateway after changing connection details inside an SSH config file.

More about client setup and the remote protocol. [Claude Code MCP](https://code.claude.com/docs/en/mcp) · [Codex MCP](https://learn.chatgpt.com/docs/extend/mcp?surface=cli) · [Codex App Server](https://learn.chatgpt.com/docs/app-server) · [Antigravity MCP](https://antigravity.google/docs/mcp)

## Use the tools

Try asking your client to run `ListTargets_remote_ssh`, then run `pwd` on `dev-box` and `git status --short` on `build-box`. Use your own SSH aliases in a real chat. Each client gets the tools for its own workflow.

| Client | Tool | Arguments and behavior |
| --- | --- | --- |
| All | `ListTargets_remote_ssh` | Lists aliases, active runtimes (`native` or `python`), and working directories from local configuration. |
| All | `SetWorkingDirectory_remote_ssh` | Takes `target` and `path`, and sets the target's default directory for this MCP session. |
| Claude Code | `Read_remote_ssh` | Takes `target`, `path`, and optional one-based `offset` and `limit`. |
| Claude Code | `Edit_remote_ssh` | Takes `target`, `path`, `old_string`, `new_string`, and optional `replace_all`. |
| Claude Code | `Write_remote_ssh` | Takes `target`, `path`, and `content`. |
| Claude Code | `Bash_remote_ssh` | Takes `target`, `command`, and an optional `timeout` in milliseconds. Uses the server's Bash login environment. |
| Codex | `exec_command_remote_ssh` | Takes `target` and `cmd`. Supports `workdir`, a POSIX-compatible `shell`, `login`, `tty`, `yield_time_ms`, and `max_output_tokens`. Use shell commands to read and search text files. |
| Codex | `write_stdin_remote_ssh` | Takes the same `target` and the returned `session_id`. Omit `chars` to poll new output. Set `tty` on the original command when it needs interactive input. |
| Codex | `apply_patch_remote_ssh` | Takes `target` and a complete Codex `patch`. The server's Codex binary handles file additions, updates, moves, and deletions. |
| Codex | `view_image_remote_ssh` | Takes `target` and `path` and returns a PNG, JPEG, GIF, or WebP as MCP image content. |
| Antigravity | `read_file_remote_ssh` | Takes `target`, `Path`, and optional `StartLine`, `EndLine`, and `ByteOffset`. Returns up to 800 lines or 46080 bytes for text, or image/audio/PDF content for media files. |
| Antigravity | `write_file_remote_ssh` | Takes `target`, `Path`, `Content`, and optional `Overwrite` or `Append`. Creates parent directories automatically and refuses to overwrite existing files unless `Overwrite` or `Append` is true. |
| Antigravity | `edit_file_remote_ssh` | Takes `target`, `Path`, and either `Target`/`Replacement` or atomic non-overlapping `Edits`. Replaces every match of each target; if any edit fails, no edits are applied. |
| Antigravity | `run_command_remote_ssh` | Takes `target`, `CommandLine`, `WaitMsBeforeAsync` (500-10000 ms), and optional `IsDaemon`. Runs in the server's Bash login environment and backgrounds unfinished commands as tasks. |
| Antigravity | `manage_task_remote_ssh` | Takes `target`, `Action` (`list`, `status`, `send_input`, `kill`), and `TaskId`/`Input` as needed to manage remote background tasks. |

Relative paths start in the target's current working directory. Set it once per target, then wait for confirmation before using relative paths. Each target connects on demand and disconnects after 10 minutes with no running or queued work. Reconnecting retains the chosen directory. Restarting the gateway restores `projectDir`. A Codex command session ID is valid on its original target and connection until its result has been collected.

For Claude Code, read existing files before editing or overwriting them, including after reconnecting. For Codex, inspect the file using a command and apply changes with a patch. Codex patches and images have a 16 MiB limit each. The MCP gateway approximates the command output token budget, and the client handles image display detail.

## Credentials and permissions

The gateway uses local SSH authentication and disables SSH agent, X11, port, and environment forwarding. Each remote backend starts with a dedicated temporary configuration and no model credentials from the local machine. The backends communicate over SSH standard input and output. The gateway opens no server-side listener.

`installRoot` stores the executable and temporary backend state. File and Bash access is governed by the remote SSH account's permissions, including any existing sudo rights. Bash commands can use the server's network and login environment. Tool inputs and outputs pass through the local client, so keep credentials and other sensitive values out of commands and results. Keep your real target lists and SSH configuration out of Git.
