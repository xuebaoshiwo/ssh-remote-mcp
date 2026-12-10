# Configuration Templates & Troubleshooting Reference

## 1. `targets.json` Schema & Precedence

```json
{
  "sshConfig": "~/.ssh/config",
  "runtime": "python",
  "targets": {
    "gpu-native": {
      "runtime": "native",
      "installRoot": "/home/ubuntu/ssh-mcp",
      "projectDir": "/home/ubuntu/work",
      "claudeBinary": "/home/ubuntu/ssh-mcp/bin/claude",
      "codexBinary": "/home/ubuntu/ssh-mcp/bin/codex"
    },
    "gpu-zero-install": {
      "projectDir": "/home/ubuntu/work"
    },
    "gpu-custom-python": {
      "runtime": "python",
      "projectDir": "/home/ubuntu/work",
      "pythonBinary": "/home/ubuntu/miniconda3/bin/python3"
    },
    "gpu-mixed": {
      "runtime": {
        "claude": "native",
        "codex": "python"
      },
      "installRoot": "/home/ubuntu/ssh-mcp",
      "projectDir": "/home/ubuntu/work",
      "claudeBinary": "/home/ubuntu/ssh-mcp/bin/claude"
    }
  }
}
```

### Runtime Resolution Precedence (Highest to Lowest)
1. Optional 4th CLI argument passed to `gateway.mjs` (`native` or `python`)
2. Per-target `runtime` (string `"native"|"python"` or object `{ "claude": ..., "codex": ..., "agy": "python" }`)
3. Top-level `runtime` (string or mode-keyed object)
4. Legacy compatibility default (when `runtime` is omitted): `"native"` if `claudeBinary` (Claude mode) or `codexBinary` (Codex mode) is present; otherwise fails with a clear error (never silently falls back).
5. Antigravity (`agy`) always uses `"python"` (setting `runtime.agy` to anything other than `"python"` is rejected).

### Path & Naming Constraints
- Alias key: must match `^[a-z0-9][a-z0-9_.-]{0,127}$` (lowercase, no duplicates).
- All remote paths (`projectDir`, `installRoot`, `claudeBinary`, `codexBinary`, `pythonBinary`) must be absolute Linux paths starting with `/`.
- In `"native"` mode: `installRoot` cannot be `/`, and `claudeBinary`/`codexBinary` must reside inside `installRoot/` with no symlinks (`realpath -e` is verified on the server).
- In `"python"` mode: only `projectDir` (or `installRoot`) is required; `pythonBinary` is optional.

---

## 2. Client MCP Registration Templates

Replace `<NODE_BIN>`, `<REPO_ROOT>`, and `<TARGETS_JSON>` with absolute local paths (on Windows, forward slashes like `C:/tools/ssh-remote-mcp/...` work cleanly). If `node` is reliably on `PATH`, `<NODE_BIN>` can simply be `"node"`.

### Claude Code (`<project>/.mcp.json`)

```json
{
  "mcpServers": {
    "claude_ssh": {
      "type": "stdio",
      "command": "<NODE_BIN>",
      "args": [
        "<REPO_ROOT>/claude-ssh-mcp/gateway.mjs",
        "<TARGETS_JSON>"
      ]
    }
  }
}
```

### Codex (`~/.codex/config.toml` or `<project>/.codex/config.toml`)

```toml
[mcp_servers.codex_ssh]
command = "<NODE_BIN>"
args = [
  "<REPO_ROOT>/claude-ssh-mcp/gateway.mjs",
  "<TARGETS_JSON>",
  "codex",
]
startup_timeout_sec = 20
tool_timeout_sec = 620
```

### Antigravity (`~/.gemini/config/mcp_config.json` or `<project>/.agents/mcp_config.json`)

```json
{
  "mcpServers": {
    "agy_ssh": {
      "command": "<NODE_BIN>",
      "args": [
        "<REPO_ROOT>/claude-ssh-mcp/gateway.mjs",
        "<TARGETS_JSON>",
        "agy"
      ],
      "timeoutSeconds": 600,
      "tools": {
        "ListTargets_remote_ssh": { "eager": true },
        "SetWorkingDirectory_remote_ssh": { "eager": true },
        "read_file_remote_ssh": { "eager": true },
        "write_file_remote_ssh": { "eager": true },
        "edit_file_remote_ssh": { "eager": true },
        "run_command_remote_ssh": { "eager": true },
        "manage_task_remote_ssh": { "eager": true }
      }
    }
  }
}
```

---

## 3. Password-to-Key Migration Commands (For Users With Password-Only SSH)

Give the user these commands to run in their **own interactive terminal** so passwords never enter chat or config files:

- **macOS / Linux**:
  ```bash
  ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519
  ssh-copy-id -i ~/.ssh/id_ed25519.pub <user>@<host> -p <port>
  ```
- **Windows PowerShell**:
  ```powershell
  ssh-keygen -t ed25519 -f "$env:USERPROFILE\.ssh\id_ed25519"
  Get-Content "$env:USERPROFILE\.ssh\id_ed25519.pub" | ssh -p <port> <user>@<host> "umask 077 && mkdir -p ~/.ssh && cat >> ~/.ssh/authorized_keys"
  ```
- Then add a clean `Host <alias>` block in `~/.ssh/config`:
  ```sshconfig
  Host <alias>
    HostName <host>
    Port <port>
    User <user>
    IdentityFile ~/.ssh/id_ed25519
    IdentitiesOnly yes
  ```
- Finally verify non-interactive login:
  ```bash
  ssh -T -a -x -o BatchMode=yes -o StrictHostKeyChecking=yes <alias> true
  ```

---

## 4. Quick Smoke Test Script (Run Locally via Node.js)

Verify `ListTargets_remote_ssh` without opening any SSH connection (replace `<MODE>` with `claude`, `codex`, or `agy`):

```bash
node -e '
const { spawn } = require("node:child_process");
const { createInterface } = require("node:readline");
const child = spawn(process.execPath, ["<REPO_ROOT>/claude-ssh-mcp/gateway.mjs", "<TARGETS_JSON>", "<MODE>"], { stdio: ["pipe", "pipe", "inherit"] });
const rl = createInterface({ input: child.stdout });
rl.once("line", line => { console.log(line); child.stdin.end(); });
child.stdin.write(JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/call", params: { name: "ListTargets_remote_ssh", arguments: {} } }) + "\n");
'
```

---

## 5. Common Errors & Fixes

| Error Message / Symptom | Root Cause | Fix |
| :--- | :--- | :--- |
| `SSH host key verification failed` | Server fingerprint is missing or changed in `known_hosts` | Have the user verify the host key interactively via `ssh <alias>` once, then re-test with `StrictHostKeyChecking=yes`. |
| `SSH authentication failed` | `BatchMode=yes` cannot prompt for passwords or locked key passphrases | Configure key-based auth (`IdentityFile` or loaded `ssh-agent`) and confirm `ssh -o BatchMode=yes <alias> true` succeeds. |
| `This alias forwards SSH environment variables` | Effective `SendEnv` or `SetEnv` in `~/.ssh/config` or system `/etc/ssh/ssh_config` | Remove `SendEnv`/`SetEnv` for this host (or use a dedicated `sshConfig` file without them). |
| `Unexpected output on the SSH MCP channel` | Remote shell startup script prints banners/text to stdout during non-interactive SSH | Guard echo/MOTD lines in remote `~/.bashrc` / `~/.profile` with `[[ $- == *i* ]]` so non-interactive SSH prints nothing. |
| `Python 3 was not found on the remote server` | `python3` is missing from `/usr/local/bin:/usr/bin:/bin` | Install `python3` on the server or set `"pythonBinary": "/abs/path/to/python3"` for that target in `targets.json`. |
| `The SSH process stopped. Check ... Claude Code / Codex installation` | In `"native"` mode: `installRoot` or binary missing, not executable, or is a symlink failing `realpath -e` | Ensure `installRoot` and binary are real non-symlink paths owned/executable by the SSH user, or switch the target to `"runtime": "python"`. |
| `has no runtime configured and no claudeBinary/codexBinary` | Target has neither `runtime` nor native binary field | Explicitly set `"runtime": "python"` (top-level or per-target) or configure `installRoot` + `claudeBinary`/`codexBinary`. |
| Tools not visible on first Antigravity turn right after startup | MCP server finished initializing right after turn 1 started | Send a follow-up message or run `/mcp` to confirm `agy_ssh` tools are active. |
