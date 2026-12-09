# Codex tools over SSH

Use `codex_ssh` for work on a server the user selects. `ListTargets_remote_ssh` lists configured aliases and current directories. Pass the chosen SSH alias as `target` on each remote operation.

- `SetWorkingDirectory_remote_ssh` sets that target's default directory for the MCP session. Wait for confirmation before using relative paths. A command's `workdir` overrides the directory for that call.
- `exec_command_remote_ssh` takes `cmd`. Use shell commands to inspect and search text files, run tests, or use Git. For commands that need stdin, start with `tty=true`.
- `write_stdin_remote_ssh` takes the same `target` and the returned `session_id`. Omit `chars` to poll for output. Send characters to a PTY session to continue interacting with it.
- `apply_patch_remote_ssh` takes a complete Codex patch with `*** Begin Patch` and `*** End Patch`. Inspect the file contents with a command to get the context for the patch.
- `view_image_remote_ssh` loads an image from the server for visual inspection.
- Each target reuses its SSH connection while commands are running. After 10 minutes without running or queued work it disconnects. A later operation reconnects and uses the selected directory. A disconnected command session ID expires.
- Use the configured local SSH authentication. Keep login credentials and keys out of tool arguments, commands, and uploaded files.
