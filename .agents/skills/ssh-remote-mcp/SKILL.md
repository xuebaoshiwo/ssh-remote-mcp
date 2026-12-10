---
name: ssh-remote-mcp
description: >-
  Guides an AI agent through interactively configuring, verifying, operating, and troubleshooting
  the ssh-remote-mcp gateway for Claude Code (claude_ssh), Codex (codex_ssh), and Antigravity
  (agy_ssh). Use this skill whenever a user hands over this repository and asks to set up, add,
  switch, test, troubleshoot, or use remote Linux servers over SSH via MCP (包括中文请求如
  “帮我配置这个 SSH MCP”、“添加远程服务器”、“切换原生/Python注入模式”等).
---

# SSH Remote MCP Setup & Usage Skill

Use this skill to turn this repository into a working, verified remote-SSH MCP setup for **Claude Code** (`claude_ssh`), **Codex** (`codex_ssh`), and/or **Antigravity (`agy`)** (`agy_ssh`), and to operate it safely afterward.

Always communicate and ask questions in the user's language.

---

## Core Rules (Non-Negotiable)

1. **Proactively ask the user for every user-owned decision.** Never guess SSH host details, remote install paths, target working directories, client scope, or whether to use `native` vs `python` runtime.
2. **Never silently switch runtimes.** Choosing `"python"` (zero-install temporary injection) vs `"native"` (pre-installed remote `claude`/`codex` binary) is strictly a user configuration choice in `targets.json`. Never invent silent fallback behavior.
3. **Protect credentials and secrets.**
   - `ssh-remote-mcp` enforces OpenSSH `BatchMode=yes` and `StrictHostKeyChecking=yes`: **interactive password login will NOT work**.
   - **Never ask the user to save plaintext passwords** in `targets.json`, `~/.ssh/config`, or scripts, and never commit `targets.json`, `.mcp.json`, `.codex/`, `.agents/mcp_config.json`, or SSH keys to Git.
   - If the user currently only has a password for a server, guide them to run `ssh-keygen` / `ssh-copy-id` (or append their public key to `~/.ssh/authorized_keys`) interactively in their own terminal so the password does not need to be stored or pasted into files.
4. **Verify end-to-end before declaring done.** Do not stop after editing JSON/TOML files—verify SSH connectivity, clean stdout, `ListTargets_remote_ssh`, and a safe read-only remote command.

---

## Phase 1: Silent Local Pre-Flight Check

Before asking questions, inspect the local environment (read-only) so you do not ask the user for facts you can already detect:

1. **Locate repo root**: Confirm `claude-ssh-mcp/gateway.mjs` exists and record its absolute path.
2. **Check Node.js (>= 22)**: Run `node -v` and resolve the absolute path to `node` (on Windows, e.g. `C:/Program Files/nodejs/node.exe`).
3. **Check OpenSSH**: Run `ssh -V`.
4. **Inspect existing SSH aliases (names only—never read private key contents)**: Check whether `~/.ssh/config` exists and list existing `Host` aliases (ignoring `*` wildcards).
5. **Inspect existing `targets.json` (if present)**: Note already-configured targets and runtimes so you know whether this is a fresh setup or an incremental update.

---

## Phase 2: Proactively Interview the User

Summarize what you detected in Phase 1 (Node path/version, OpenSSH status, existing SSH aliases if any), then **ask the user all missing decisions in one clear, structured message** (adapt and skip anything the user already told you):

### Required Decisions Checklist

1. **Target Client(s) & Registration Scope**
   - Which local client(s) do you want to configure?
     - **Claude Code** (`claude_ssh`)
     - **Codex** (`codex_ssh`)
     - **Antigravity (`agy`)** (`agy_ssh`)
   - Should the MCP be registered **globally** (user-level: `~/.codex/config.toml`, `~/.gemini/config/mcp_config.json`) or **per-project** (`.mcp.json`, `<project>/.codex/config.toml`, `<project>/.agents/mcp_config.json`)? If per-project, which workspace path?

2. **Remote Linux Server(s) & SSH Access**
   - Which Linux server(s) should be added?
   - Are they already configured in `~/.ssh/config` (or another SSH config file), or do we need to add new `Host` entries?
   - For any server **not yet in SSH config**, ask for:
     - Preferred **SSH alias** (lowercase letters/digits/`_.-`, e.g. `gpu-1`)
     - **HostName** (IP or domain), **Port** (default `22`), **User**, and optional **ProxyJump** (jump host)
     - **Authentication method**: existing private key path (`IdentityFile`), `ssh-agent`, or currently password-only
     - Custom `sshConfig` file path (only if not `~/.ssh/config`)

3. **Default Remote Working Directory (`projectDir`)**
   - For each server, what absolute Linux directory (e.g. `/home/ubuntu/work`) should be the initial `projectDir`?

4. **Remote Runtime Mode (`python` vs `native`) — Must Be User-Chosen**
   - *(Note: Antigravity `agy_ssh` always uses `"python"`.)*
   - For **Claude Code** and **Codex**, present the two options briefly and ask which to use (can be set globally, per-server, or per-client such as `{ "claude": "native", "codex": "python" }`):
     - **`"python"` (zero-install temporary injection — easiest for any Linux host)**: Streams a lightweight stdlib Python 3 helper over SSH on connect and cleans it up on disconnect. Requires only remote `/bin/bash`, `mktemp`, and `python3`. No remote CLI installation needed.
     - **`"native"` (pre-installed remote official binary)**: Runs remote `claude mcp serve` or `codex app-server` for 100% native tool and patch engine semantics.

5. **Runtime-Specific Follow-Up Questions**
   - **If any server uses `"native"`**:
     - Where on the remote server should `installRoot` live? (Must be a dedicated absolute Linux directory owned by the SSH account, not `/`, with no symlinks in the path.)
     - Are the matching-architecture `claude` / `codex` binaries already installed inside `installRoot` (and at what exact paths), or do you want help installing them there? If installing, does the server have internet/proxy access or do we need to transfer binaries from local?
   - **If any server uses `"python"`**:
     - Is `python3` in standard paths (`/usr/local/bin:/usr/bin:/bin`), or should a specific `pythonBinary` (e.g. conda/venv Python) be configured? *(You can also auto-detect this over SSH once SSH works.)*

Wait for the user's answers before modifying SSH configs, installing remote binaries, or writing `targets.json` and client MCP configs.

---

## Phase 3: Execute Setup Step by Step

Read [references/config-and-troubleshooting.md](./references/config-and-troubleshooting.md) when writing config files or diagnosing errors.

### Step 1: Configure & Verify OpenSSH

1. Add or update `Host <alias>` in the chosen SSH config file (if requested by the user).
2. Check effective SSH options for forbidden env forwarding:
   ```bash
   ssh -F <sshConfig> -G <alias> | grep -iE '^(sendenv|setenv) '
   ```
   *(On Windows PowerShell use `Select-String -Pattern '^(sendenv|setenv)\s+\S'`.)*
   `gateway.mjs` rejects any alias with effective `SendEnv` or `SetEnv`. If present, help the user remove or override it in their SSH config.
3. If the server currently uses password login or has no `known_hosts` entry yet:
   - Guide the user to generate an SSH key (if needed), install the public key into remote `~/.ssh/authorized_keys`, and accept the host key fingerprint interactively in their terminal.
4. Confirm non-interactive SSH works and produces **zero bytes on stdout** (startup banners on stdout break JSON-RPC):
   ```bash
   ssh -F <sshConfig> -T -a -x -o BatchMode=yes -o StrictHostKeyChecking=yes <alias> true
   ```
   Verify exit code is `0` and stdout is completely empty.

### Step 2: Prepare Each Remote Linux Server

- **For `"python"` targets**:
  - Verify `/bin/bash`, `mktemp`, `python3` (or `pythonBinary`), and `projectDir` exist on the remote server.
  - If `installRoot` is also set on a `"python"` target, verify `realpath -e "$installRoot"` equals `"$installRoot"`.
- **For `"native"` targets**:
  - Create or verify `installRoot` (owned by the SSH account, real path with no symlinks).
  - Verify or install the official Linux binary (`claude` and/or `codex`) matching `uname -m` inside `installRoot/` as a regular executable file (not a symlink outside `installRoot`, because `gateway.mjs` enforces `realpath -e "$binary" = "$binary"` and `binary.startsWith(installRoot + '/')`).
  - Confirm `test -x "$binary"` passes.

### Step 3: Write `targets.json`

Create or update `<repo>/targets.json` using the schema in [references/config-and-troubleshooting.md](./references/config-and-troubleshooting.md):
- Set top-level `sshConfig` (if custom) and `runtime` (or per-target `runtime`).
- Use absolute Linux paths for `projectDir`, `installRoot`, `claudeBinary`, `codexBinary`, and optional `pythonBinary`.
- Confirm `targets.json` remains gitignored (`git check-ignore targets.json`).

### Step 4: Register the MCP Server in the Chosen Client(s)

Merge the appropriate snippet from [references/config-and-troubleshooting.md](./references/config-and-troubleshooting.md) into the user's chosen config file(s), replacing all paths with absolute local paths (forward slashes work on Windows):
- **Claude Code**: `<project>/.mcp.json` (`claude_ssh`, args: `[gateway.mjs, targets.json]`)
- **Codex**: `~/.codex/config.toml` or `<project>/.codex/config.toml` (`[mcp_servers.codex_ssh]`, args: `[gateway.mjs, targets.json, "codex"]`)
- **Antigravity (`agy`)**: `~/.gemini/config/mcp_config.json` or `<project>/.agents/mcp_config.json` (`agy_ssh`, args: `[gateway.mjs, targets.json, "agy"]`, with `eager: true` on all 7 tools)

*(Optional: a 4th CLI arg `native` or `python` can be appended to `args` if the user wants a dedicated MCP registration that overrides `targets.json`.)*

### Step 5: End-to-End Verification

Before reporting completion, verify each configured client mode directly against `gateway.mjs`:
1. Run an automated JSON-RPC check (sending `initialize` and `tools/call` for `ListTargets_remote_ssh`) and verify:
   - No error is returned.
   - Every target appears with the exact `runtime` (`native` or `python`) and `projectDir` the user chose.
2. Run a safe read-only remote command (`pwd && hostname`) on each configured target through the gateway to confirm SSH launch, helper/binary initialization, and tool execution all succeed.
3. Remind the user to **open a new chat session / restart the client** so the client reloads the newly registered MCP server (and for Claude Code / Antigravity, check `/mcp` to confirm tools are visible).

---

## Phase 4: Operating & Maintaining the MCP After Setup

When using `claude_ssh`, `codex_ssh`, or `agy_ssh` in daily work:

1. **Discover targets first**: Call `ListTargets_remote_ssh` to view aliases, active `runtime` (`native` vs `python`), and current working directories. Ask the user if the target server is ambiguous.
2. **Set working directory before relative paths**: Call `SetWorkingDirectory_remote_ssh` and wait for confirmation before passing relative file paths on that target.
3. **Follow client-specific workflow habits**:
   - **Claude Code (`claude_ssh`)**: Call `Read_remote_ssh` before `Edit_remote_ssh` or overwriting an existing file with `Write_remote_ssh` (including after an SSH reconnect). Use `Bash_remote_ssh` for shell/search commands.
   - **Codex (`codex_ssh`)**: Use `exec_command_remote_ssh` (`tty: true` for interactive stdin) + `write_stdin_remote_ssh` for shell work, `apply_patch_remote_ssh` with `*** Begin Patch` ... `*** End Patch` for file edits, and `view_image_remote_ssh` for images.
   - **Antigravity (`agy_ssh`)**: Use `read_file_remote_ssh`, `write_file_remote_ssh`, `edit_file_remote_ssh`, `run_command_remote_ssh`, and `manage_task_remote_ssh`.
4. **Connection lifecycle**: SSH connects on demand and closes after 10 minutes of inactivity (when no commands/tasks are running). Reconnecting preserves the session's chosen working directory, but old Codex `session_id`s and Antigravity `TaskId`s expire on disconnect.
5. **Switching a server between `native` and `python` later**: Edit `"runtime"` in `targets.json` (and add/remove `installRoot`/`claudeBinary`/`codexBinary` as needed). On the next tool call, the gateway automatically detects the route change, closes the old SSH connection, and reconnects using the new runtime.
6. **Security hygiene**: Never put passwords, API keys, or private keys in tool arguments, commands, or uploaded files.

For full config templates and common error fixes, see [references/config-and-troubleshooting.md](./references/config-and-troubleshooting.md).
