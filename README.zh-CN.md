# Claude Code、Codex 和 Antigravity 的远程 SSH MCP

[English](README.md)

在本机运行 Claude Code、Codex 或 Antigravity（`agy`），通过 SSH 到 Linux 服务器读取文件、编辑代码和运行 Bash。三种接入共用本机 MCP 网关，按 `target` 选择服务器，可以在同一会话中切换。登录和模型请求由本机客户端处理。

| 本机客户端 | MCP 注册名 | SSH 服务器上的执行方式 |
| --- | --- | --- |
| Claude Code | `claude_ssh` | `"native"` 运行时通过 `claude mcp serve` 调用原生工具，或 `"python"` 免预装运行时通过 SSH 临时注入 Python 3 helper 执行 |
| Codex | `codex_ssh` | `"native"` 运行时通过 `codex app-server` 和原生补丁引擎执行，或 `"python"` 免预装运行时通过 SSH 临时注入 Python 3 helper（含 PTY 会话、`apply_patch` 与读图） |
| Antigravity (`agy`) | `agy_ssh` | `"python"` 运行时通过 SSH 临时注入轻量 Python 3 helper，原生执行 Antigravity 的 `read_file`、`write_file`、`edit_file`、`run_command` 和 `manage_task` |

## 配置

> **让 Agent 帮你交互式配置：** 本仓库内置了配置与使用 Skill：[.agents/skills/ssh-remote-mcp/SKILL.md](.agents/skills/ssh-remote-mcp/SKILL.md)（Codex 与 Antigravity 打开仓库会自动发现，也可直接指给 Claude Code 阅读）。把仓库交给 Agent 并让它帮你配置 `ssh-remote-mcp`，它会自动检查本机环境，并主动向你询问 SSH 连接信息、运行时选择（`python` 免预装或 `native` 原生预装）、远端安装路径及客户端作用域，完成后自动做端到端验证。

1. **准备本机。** 安装 Node.js 22 或更新版本和 OpenSSH。Windows 使用系统 OpenSSH，其他平台从 `PATH` 查找 `ssh`。为每台服务器配置 SSH `Host` 别名并核验主机密钥。把 `dev-box` 替换为你的别名，确认 `ssh -o BatchMode=yes dev-box true` 可以用本机密钥或 SSH agent 完成认证。
2. **准备 Linux 服务器。**
   - **免预装 `"python"` 运行时**（Claude Code、Codex、Antigravity 均支持）：无需在远端额外安装二进制，只要服务器具备 `/bin/bash`、`mktemp` 和 `python3` 即可（如果 `python3` 不在 `/usr/local/bin:/usr/bin:/bin`，可在目标中可选填写 `pythonBinary`；若配置了 `installRoot` 还会使用 `realpath`）。
   - **预装 `"native"` 运行时**（Claude Code 和 Codex 可选）：建一个由 SSH 账号拥有的专用目录（`installRoot`），从官方发布渠道取得与服务器架构匹配的 `claude` 或 `codex` 二进制安装在该目录内（填写可执行文件的实际路径，避免使用符号链接）。开发验证使用过 Claude Code 2.1.330、Codex 0.167.0 和 0.170.0。
3. **创建目标清单并显式配置运行时。** 将 [targets.example.json](examples/targets.example.json) 复制为 `targets.json`，替换示例别名和路径。走 `"native"` 还是 `"python"` 完全由用户配置决定（不会交由 Agent 选择，也不会在失败时静默降级）：
   - 可在顶层配置 `"runtime"`（`"python"`、`"native"` 或按客户端分别配置的对象 `{ "claude": "native", "codex": "python" }`），也可在单台目标中覆盖 `"runtime"`；还可以给 `gateway.mjs` 传可选的第 4 个命令行参数（`native` 或 `python`）做全局强制覆盖。
   - 生效优先级：命令行第 4 参数 > 单台目标 `runtime` > 顶层 `runtime` > 旧版兼容推导（未配置 `runtime` 且填了 `claudeBinary`/`codexBinary` 时默认 `"native"`）。Antigravity（`agy`）固定使用 `"python"`。
   - `"native"` 目标需要填写 `installRoot` 和对应二进制字段，`projectDir` 默认等于 `installRoot`；`"python"` 目标只需 `projectDir`（或 `installRoot`），`pythonBinary` 为可选字段。所有路径均使用 Linux 绝对路径，同一份清单可同时服务三种客户端并混跑 `"native"` 与 `"python"` 目标。
4. **注册本机 MCP。** 把示例中的路径替换为本机绝对路径。Windows 路径可以使用正斜杠，例如 `C:/tools/ssh-remote-mcp/targets.json`。如果客户端在 `PATH` 中找不到 `node`，将 `command` 改成 Node.js 可执行文件的绝对路径。

| 客户端 | 配置示例 | 注册位置 |
| --- | --- | --- |
| Claude Code | [claude.mcp.example.json](examples/claude.mcp.example.json) | 将 `claude_ssh` 合并到项目 `.mcp.json` 的 `mcpServers`。新开会话，按提示批准服务器，再用 `/mcp` 检查。 |
| Codex | [codex.config.example.toml](examples/codex.config.example.toml) | 将 `[mcp_servers.codex_ssh]` 合并到本机用户的 `~/.codex/config.toml`。只在某个项目使用时，合并到受信任项目的 `.codex/config.toml`。完成后新开会话。 |
| Antigravity (`agy`) | [agy.mcp_config.example.json](examples/agy.mcp_config.example.json) | 将 `agy_ssh` 合并到全局 `~/.gemini/config/mcp_config.json` 或项目 `<workspace>/.agents/mcp_config.json` 的 `mcpServers`（建议为全部工具开启 `eager: true`）。完成后新开会话并用 `/mcp` 检查。 |

`targets.json` 顶层的 `sshConfig` 默认是 `~/.ssh/config`，单个目标可以覆盖。支持绝对路径、以 `~/` 开头的路径和相对于 `targets.json` 的路径。为这些别名选择没有生效的 `SendEnv` 或 `SetEnv` 条目的 SSH 配置。修改 SSH 配置文件中的连接信息后，重启本机网关。

客户端配置和远程协议的参考文档见 [Claude Code MCP](https://code.claude.com/docs/en/mcp)、[Codex MCP](https://learn.chatgpt.com/docs/extend/mcp?surface=cli)、[Codex App Server](https://learn.chatgpt.com/docs/app-server) 和 [Antigravity MCP](https://antigravity.google/docs/mcp)。

## 使用工具

可以对客户端说「用 `ListTargets_remote_ssh` 列出服务器，在 `dev-box` 上运行 `pwd`，再去 `build-box` 运行 `git status --short`」。实际使用时替换成你的 SSH 别名。

| 客户端 | 工具 | 参数和行为 |
| --- | --- | --- |
| 全部 | `ListTargets_remote_ssh` | 从本机配置列出别名、生效运行时（`native` 或 `python`）和工作目录。 |
| 全部 | `SetWorkingDirectory_remote_ssh` | 传入 `target` 和 `path`，为该目标设置当前 MCP 会话的默认目录。 |
| Claude Code | `Read_remote_ssh` | 传入 `target` 和 `path`，可选从 1 开始的 `offset` 及行数 `limit`。 |
| Claude Code | `Edit_remote_ssh` | 传入 `target`、`path`、`old_string`、`new_string` 和可选的 `replace_all`。 |
| Claude Code | `Write_remote_ssh` | 传入 `target`、`path`、`content`。 |
| Claude Code | `Bash_remote_ssh` | 传入 `target`、`command` 和可选的毫秒数 `timeout`。使用服务器的 Bash 登录环境。 |
| Codex | `exec_command_remote_ssh` | 传入 `target` 和 `cmd`。可选 `workdir`、兼容 POSIX 的 `shell`、`login`、`tty`、`yield_time_ms` 和 `max_output_tokens`。通过命令读取和搜索文本。 |
| Codex | `write_stdin_remote_ssh` | 传入同一个 `target` 和命令返回的 `session_id`，省略 `chars` 时轮询输出。需要交互输入时，启动命令时启用 `tty`。 |
| Codex | `apply_patch_remote_ssh` | 传入 `target` 和完整的 Codex `patch`。由服务器上的 Codex 执行文件新增、修改、移动和删除。 |
| Codex | `view_image_remote_ssh` | 传入 `target` 和 `path`，读取 PNG、JPEG、GIF 或 WebP，作为 MCP 图片返回。 |
| Antigravity | `read_file_remote_ssh` | 传入 `target`、`Path`，可选 `StartLine`、`EndLine`、`ByteOffset`。文本单次最多返回 800 行或 46080 字节；图片/音频/PDF 以对应媒体内容返回。 |
| Antigravity | `write_file_remote_ssh` | 传入 `target`、`Path`、`Content`，可选 `Overwrite` 或 `Append`。自动创建父目录；文件已存在时除非显式允许覆盖或追加否则报错。 |
| Antigravity | `edit_file_remote_ssh` | 传入 `target`、`Path`，传 `Target`/`Replacement` 或批量非重叠 `Edits`。原子执行，任一编辑失败则全部不落盘并列出全部失败原因。 |
| Antigravity | `run_command_remote_ssh` | 传入 `target`、`CommandLine`、`WaitMsBeforeAsync`（500-10000 ms）及可选 `IsDaemon`。在服务器登录 Bash 环境执行，超时未结束则转后台任务并返回 `TaskId`。 |
| Antigravity | `manage_task_remote_ssh` | 传入 `target`、`Action`（`list`、`status`、`send_input`、`kill`）及对应 `TaskId`/`Input`，管理远端后台任务。 |

相对路径从对应目标的当前工作目录开始解析。可以分别设置每个目标的目录，等工具确认后再使用相对路径。SSH 按需建立。该目标连续 10 分钟没有运行中或排队的工作时，连接自动关闭。重新连接会沿用本会话中选定的目录，重启网关会恢复 `projectDir`。Codex 的命令会话 ID 在原目标和原连接中有效，取回最终结果后失效。

使用 Claude Code 时，编辑或覆盖已有文件前先读取，连接重建后也要重新读取。使用 Codex 时，先用命令查看文件，再用补丁修改。Codex 的单次补丁和图片上限均为 16 MiB。网关近似计算命令输出的 token 预算，图片显示细节由客户端处理。

## 凭证和权限

网关使用本机 SSH 认证，关闭 SSH agent、X11、端口和环境变量转发。远端后端使用各自独立的临时配置启动，本机模型登录凭证留在本机。后端通过 SSH 标准输入输出通信，无需开放额外服务端端口。

`installRoot` 用于存放可执行文件和后端临时状态。文件和 Bash 的访问权限由远端 SSH 账号决定，包括该账号已有的 sudo 权限。Bash 命令可使用服务器自身的网络和登录环境。工具的输入输出会经过本机客户端，使用时应避免命令或结果包含凭证等敏感信息。真实目标清单和 SSH 配置应留在 Git 仓库之外。
