# Antigravity tools over SSH

Use `agy_ssh` when the user asks to inspect, edit, or run commands on a remote Linux server. Call `ListTargets_remote_ssh` to view configured SSH aliases and their current working directories. Pass the selected alias as `target` on every remote operation, and ask the user if the target is ambiguous.

- Use `SetWorkingDirectory_remote_ssh` to change a target's default working directory for this MCP session. Wait for confirmation before using relative paths on that target.
- `read_file_remote_ssh` mirrors Antigravity's native `read_file` (`Path`, optional `StartLine`, `EndLine`, `ByteOffset`), returning up to 800 lines or 46080 bytes per text read, or image/audio/PDF content for media files.
- `write_file_remote_ssh` mirrors `write_file` (`Path`, `Content`, optional `Overwrite` or `Append`). Parent directories are created automatically; existing files are not overwritten unless `Overwrite=true` or `Append=true`.
- `edit_file_remote_ssh` mirrors `edit_file` (`Path`, `Target`/`Replacement` or atomic non-overlapping `Edits`). Every occurrence of `Target` is replaced; if any edit fails, no edits are applied.
- `run_command_remote_ssh` mirrors `run_command` (`CommandLine`, `WaitMsBeforeAsync`, optional `IsDaemon`, `toolSummary`) in the remote Linux server's login Bash environment starting at the target's current working directory. Commands still running after `WaitMsBeforeAsync` continue in the background and return a `TaskId`.
- `manage_task_remote_ssh` mirrors `manage_task` (`Action`: `list`, `status`, `send_input`, `kill`, with `TaskId` and `Input` as needed) to manage background tasks on that target.
- Each target connects on demand and disconnects after 10 minutes with no running or queued work. Reconnecting keeps the chosen working directory; disconnecting terminates any remaining tasks on that session.
- Use the configured local SSH authentication. Keep login credentials, tokens, and secrets out of tool arguments, commands, and uploaded files.
