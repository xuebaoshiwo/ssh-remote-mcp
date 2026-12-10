import atexit
import base64
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time

MAX_READ_LINES = 800
MAX_READ_BYTES = 46080
MAX_MEDIA_BYTES = 16 * 1024 * 1024
MAX_TASK_OUTPUT_BYTES = 1024 * 1024
MAX_TASKS = 64

write_lock = threading.Lock()
tasks_lock = threading.Lock()
tasks = {}
next_task_num = 0
active_task_count = 0

ENTER_SERVER_SHELL = "\n".join([
    "set -eu",
    'mapfile -d "" -t server_environment < "$1"',
    'if (( ${#server_environment[@]} > 0 )); then export "${server_environment[@]}"; fi',
    'exec /bin/bash --login -c "$2"',
])


def send_json(obj):
    line = json.dumps(obj, ensure_ascii=False) + "\n"
    with write_lock:
        sys.stdout.write(line)
        sys.stdout.flush()


def send_result(req_id, result):
    send_json({"jsonrpc": "2.0", "id": req_id, "result": result})


def send_error(req_id, code, message):
    send_json({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})


def notify_active_tasks(count):
    send_json({"jsonrpc": "2.0", "method": "agy/activeTasks", "params": {"count": count}})


def sh_quote(value):
    return "'" + value.replace("'", "'\\''") + "'"


def detect_media(header, path):
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return ("image", "image/png")
    if header.startswith(b"\xff\xd8\xff"):
        return ("image", "image/jpeg")
    if header.startswith(b"GIF87a") or header.startswith(b"GIF89a"):
        return ("image", "image/gif")
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return ("image", "image/webp")
    if header.startswith(b"%PDF-"):
        return ("pdf", "application/pdf")
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WAVE":
        return ("audio", "audio/wav")
    if header.startswith(b"OggS"):
        return ("audio", "audio/ogg")
    if header.startswith(b"fLaC"):
        return ("audio", "audio/flac")
    if header.startswith(b"ID3") or (len(header) >= 2 and header[0] == 0xFF and (header[1] & 0xE0) == 0xE0):
        ext = os.path.splitext(path)[1].lower()
        if ext in (".mp3", ".aac"):
            return ("audio", "audio/mpeg" if ext == ".mp3" else "audio/aac")
        if header.startswith(b"ID3"):
            return ("audio", "audio/mpeg")
    if len(header) >= 12 and header[4:8] == b"ftyp":
        ext = os.path.splitext(path)[1].lower()
        if ext in (".m4a", ".mp4", ".mov"):
            kind = "audio" if ext == ".m4a" else "video"
            mime = "audio/mp4" if ext == ".m4a" else ("video/quicktime" if ext == ".mov" else "video/mp4")
            return (kind, mime)
    return None


def safe_utf8_slice(raw_bytes, offset, max_bytes):
    total_bytes = len(raw_bytes)
    if offset >= total_bytes:
        return ("", total_bytes, False)
    end = min(total_bytes, offset + max_bytes)
    truncated = end < total_bytes
    if truncated:
        # Avoid splitting a multibyte UTF-8 code point at the end boundary.
        back = 0
        while end > offset and back < 4 and (raw_bytes[end] & 0xC0) == 0x80:
            end -= 1
            back += 1
        if end == offset:
            end = min(total_bytes, offset + max_bytes)
    chunk = raw_bytes[offset:end]
    return (chunk.decode("utf-8", errors="replace"), end, truncated)


def handle_set_cwd(params):
    path = params.get("path")
    if not isinstance(path, str) or not path.startswith("/"):
        raise ValueError("Working directory must be an absolute Linux path.")
    if not os.path.exists(path):
        raise ValueError(f"Directory does not exist: {path}")
    if not os.path.isdir(path):
        raise ValueError(f"Path is not a directory: {path}")
    return {"path": os.path.realpath(path)}


def handle_read_file(params):
    path = params.get("path")
    start_line = params.get("startLine")
    end_line = params.get("endLine")
    byte_offset = params.get("byteOffset") or 0

    if not isinstance(path, str) or not path.startswith("/"):
        raise ValueError("Path must be an absolute Linux path.")
    if not os.path.exists(path):
        raise ValueError(f"File not found: {path}")
    if os.path.isdir(path):
        raise ValueError(f"Path is a directory, not a file: {path}")
    if byte_offset < 0:
        raise ValueError("ByteOffset must be >= 0.")
    if start_line is not None and start_line < 1:
        raise ValueError("StartLine must be >= 1.")
    if end_line is not None and end_line < 1:
        raise ValueError("EndLine must be >= 1.")
    if start_line is not None and end_line is not None and end_line < start_line:
        raise ValueError("EndLine must be >= StartLine.")

    size = os.path.getsize(path)
    with open(path, "rb") as f:
        header = f.read(16)

    media = detect_media(header, path)
    if media is not None:
        kind, mime_type = media
        if size > MAX_MEDIA_BYTES:
            raise ValueError(f"Media file exceeds {MAX_MEDIA_BYTES // (1024 * 1024)} MiB limit ({size} bytes).")
        with open(path, "rb") as f:
            data = f.read()
        return {
            "kind": kind,
            "mimeType": mime_type,
            "dataBase64": base64.b64encode(data).decode("ascii"),
            "size": len(data),
        }

    with open(path, "rb") as f:
        sample = f.read(8192)
    if b"\x00" in sample:
        raise ValueError(f"File appears to be an unsupported binary file: {path}")

    with open(path, "rb") as f:
        raw = f.read()

    if len(raw) == 0:
        return {
            "kind": "text",
            "text": "Showing lines 0-0 of 0 (empty file)",
            "totalLines": 0,
        }

    text = raw.decode("utf-8", errors="replace")
    lines = text.splitlines()
    total_lines = len(lines)

    s = start_line if start_line is not None else 1
    if s > total_lines:
        return {
            "kind": "text",
            "text": f"StartLine {s} is past end of file ({total_lines} lines).",
            "totalLines": total_lines,
        }

    requested_end = end_line if end_line is not None else total_lines
    effective_end = min(total_lines, requested_end)
    truncated_by_lines = False
    if effective_end - s + 1 > MAX_READ_LINES:
        effective_end = s + MAX_READ_LINES - 1
        truncated_by_lines = True

    numbered = "\n".join(f"{idx}: {lines[idx - 1]}" for idx in range(s, effective_end + 1))
    numbered_bytes = numbered.encode("utf-8")
    sliced_text, next_offset, truncated_by_bytes = safe_utf8_slice(numbered_bytes, byte_offset, MAX_READ_BYTES)

    header_parts = [f"Showing lines {s}-{effective_end} of {total_lines}"]
    if byte_offset > 0 or truncated_by_bytes:
        header_parts.append(f"(bytes {byte_offset}-{next_offset} of {len(numbered_bytes)})")
    if truncated_by_bytes:
        header_parts.append(f"[truncated by {MAX_READ_BYTES}-byte limit; pass ByteOffset={next_offset} to continue]")
    elif truncated_by_lines:
        header_parts.append(f"[truncated at {MAX_READ_LINES} lines; pass StartLine={effective_end + 1} to continue]")

    output = " ".join(header_parts)
    if sliced_text:
        output += "\n" + sliced_text
    return {
        "kind": "text",
        "text": output,
        "totalLines": total_lines,
        "startLine": s,
        "endLine": effective_end,
        "truncatedByLines": truncated_by_lines,
        "truncatedByBytes": truncated_by_bytes,
        "nextByteOffset": next_offset if truncated_by_bytes else None,
    }


def handle_write_file(params):
    path = params.get("path")
    content = params.get("content")
    overwrite = bool(params.get("overwrite", False))
    append = bool(params.get("append", False))

    if not isinstance(path, str) or not path.startswith("/"):
        raise ValueError("Path must be an absolute Linux path.")
    if not isinstance(content, str):
        raise ValueError("Content must be a string.")
    if overwrite and append:
        raise ValueError("Append cannot be combined with Overwrite=true.")
    if os.path.isdir(path):
        raise ValueError(f"Path is a directory: {path}")

    existed = os.path.exists(path)
    if existed and not overwrite and not append:
        raise ValueError(f"File already exists: {path}. Set Overwrite=true to replace or Append=true to append.")

    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)

    data = content.encode("utf-8")
    if append:
        with open(path, "ab") as f:
            f.write(data)
        action = "appended" if existed else "created"
    else:
        existing_mode = os.stat(path).st_mode if existed else None
        fd, tmp_path = tempfile.mkstemp(prefix=".agy-write-", dir=parent or "/")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            if existing_mode is not None:
                os.chmod(tmp_path, existing_mode)
            os.replace(tmp_path, path)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise
        action = "overwritten" if existed else "created"

    return {"path": path, "action": action, "bytesWritten": len(data)}


def handle_edit_file(params):
    path = params.get("path")
    target = params.get("target")
    replacement = params.get("replacement")
    edits = params.get("edits")

    if not isinstance(path, str) or not path.startswith("/"):
        raise ValueError("Path must be an absolute Linux path.")
    if not os.path.exists(path):
        raise ValueError(f"File not found: {path}")
    if os.path.isdir(path):
        raise ValueError(f"Path is a directory: {path}")

    has_single = target is not None or replacement is not None
    has_multi = edits is not None
    if has_single and has_multi:
        raise ValueError("Provide either Target/Replacement or Edits, not both.")
    if not has_single and not has_multi:
        raise ValueError("Provide Target and Replacement, or Edits.")

    if has_single:
        if target is None or replacement is None:
            raise ValueError("Both Target and Replacement are required when Edits is not set.")
        ops = [(1, target, replacement)]
    else:
        if not isinstance(edits, list) or len(edits) == 0:
            raise ValueError("Edits must be a non-empty array.")
        ops = []
        for idx, item in enumerate(edits, start=1):
            if not isinstance(item, dict) or "Target" not in item or "Replacement" not in item:
                raise ValueError(f"Edit #{idx} must contain Target and Replacement.")
            ops.append((idx, item["Target"], item["Replacement"]))

    with open(path, "rb") as f:
        raw = f.read()
    if b"\x00" in raw[:8192]:
        raise ValueError(f"Cannot edit binary file: {path}")

    original = raw.decode("utf-8")
    errors = []
    spans = []  # (start, end, edit_idx, replacement)
    per_edit_counts = {}

    for edit_idx, tgt, rep in ops:
        if not isinstance(tgt, str) or len(tgt) == 0:
            errors.append(f"Edit #{edit_idx}: Target must be a non-empty string.")
            continue
        if not isinstance(rep, str):
            errors.append(f"Edit #{edit_idx}: Replacement must be a string.")
            continue
        pos = 0
        count = 0
        while True:
            found = original.find(tgt, pos)
            if found == -1:
                break
            spans.append((found, found + len(tgt), edit_idx, rep))
            pos = found + len(tgt)
            count += 1
        if count == 0:
            preview = tgt if len(tgt) <= 80 else tgt[:77] + "..."
            errors.append(f"Edit #{edit_idx}: Target not found in file ({preview!r}).")
        else:
            per_edit_counts[edit_idx] = count

    spans.sort(key=lambda item: (item[0], item[1]))
    for i in range(1, len(spans)):
        prev_start, prev_end, prev_idx, _ = spans[i - 1]
        curr_start, curr_end, curr_idx, _ = spans[i]
        if prev_end > curr_start:
            errors.append(
                f"Edit #{prev_idx} (bytes {prev_start}-{prev_end}) overlaps with Edit #{curr_idx} (bytes {curr_start}-{curr_end})."
            )

    if errors:
        raise ValueError("No edits were applied:\n" + "\n".join(errors))

    parts = []
    cursor = 0
    for start, end, _, rep in spans:
        parts.append(original[cursor:start])
        parts.append(rep)
        cursor = end
    parts.append(original[cursor:])
    updated = "".join(parts)

    existing_mode = os.stat(path).st_mode
    parent = os.path.dirname(path) or "/"
    fd, tmp_path = tempfile.mkstemp(prefix=".agy-edit-", dir=parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(updated.encode("utf-8"))
        os.chmod(tmp_path, existing_mode)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise

    return {
        "path": path,
        "editsApplied": len(ops),
        "replacements": len(spans),
    }


class CommandTask:
    def __init__(self, task_id, command_line, cwd, is_daemon, tool_summary, proc):
        self.task_id = task_id
        self.command_line = command_line
        self.cwd = cwd
        self.is_daemon = is_daemon
        self.tool_summary = tool_summary
        self.proc = proc
        self.started_at = time.monotonic()
        self.finished_at = None
        self.exit_code = None
        self.killed = False
        self.done = threading.Event()
        self.buf_lock = threading.Lock()
        self.chunks = []
        self.total_bytes = 0
        self.truncated = False
        self.reader = threading.Thread(target=self._read_loop, daemon=True)
        self.reader.start()

    def _read_loop(self):
        global active_task_count
        try:
            stream = self.proc.stdout
            while True:
                data = stream.read(4096)
                if not data:
                    break
                with self.buf_lock:
                    if self.total_bytes + len(data) <= MAX_TASK_OUTPUT_BYTES:
                        self.chunks.append(data)
                        self.total_bytes += len(data)
                    else:
                        self.truncated = True
                        # Retain the tail up to MAX_TASK_OUTPUT_BYTES so recent logs stay visible.
                        combined = b"".join(self.chunks) + data
                        tail = combined[-MAX_TASK_OUTPUT_BYTES:]
                        self.chunks = [tail]
                        self.total_bytes = len(tail)
        except Exception:
            pass
        finally:
            try:
                rc = self.proc.wait()
            except Exception:
                rc = -1
            self.exit_code = rc
            self.finished_at = time.monotonic()
            self.done.set()
            with tasks_lock:
                active_task_count = sum(1 for t in tasks.values() if not t.done.is_set())
                count = active_task_count
            notify_active_tasks(count)

    def output_text(self, max_chars=40000):
        with self.buf_lock:
            raw = b"".join(self.chunks)
            truncated = self.truncated
        text = raw.decode("utf-8", errors="replace")
        if len(text) > max_chars:
            half = max_chars // 2
            text = text[:half] + "\n... output truncated ...\n" + text[-half:]
            truncated = True
        return text, truncated

    def elapsed_seconds(self):
        end = self.finished_at if self.finished_at is not None else time.monotonic()
        return round(end - self.started_at, 3)

    def status_str(self):
        if not self.done.is_set():
            return "running"
        return "killed" if self.killed else "exited"

    def kill(self):
        if self.done.is_set():
            return
        self.killed = True
        try:
            os.killpg(self.proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except Exception:
            try:
                self.proc.terminate()
            except Exception:
                pass
        if not self.done.wait(timeout=1.5):
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
            self.done.wait(timeout=1.5)


def evict_finished_tasks():
    if len(tasks) < MAX_TASKS:
        return
    finished = [tid for tid, t in tasks.items() if t.done.is_set()]
    for tid in finished:
        del tasks[tid]
        if len(tasks) < MAX_TASKS:
            return
    if len(tasks) >= MAX_TASKS:
        raise ValueError("Too many background tasks are running on this target. Kill or wait for a task first.")


def build_shell_argv(command_line, cwd):
    script = "\n".join([
        "unset SSH_CONNECTION SSH_CLIENT SSH_TTY SSH_AUTH_SOCK SSH_AGENT_PID",
        "unset ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN CLAUDE_CODE_OAUTH_TOKEN CLAUDE_CODE_SESSION_ACCESS_TOKEN CLAUDE_API_KEY",
        "unset OPENAI_API_KEY CODEX_API_KEY CHATGPT_AUTH_TOKEN",
        "cd -- " + sh_quote(cwd) + " || exit",
        command_line,
    ])
    env_file = os.environ["AGY_SSH_BASH_ENV"]
    return ["/usr/bin/env", "-i", "/bin/bash", "-c", ENTER_SERVER_SHELL, "_", env_file, script]


def handle_run_command(params):
    global next_task_num, active_task_count
    command_line = params.get("commandLine")
    cwd = params.get("cwd")
    wait_ms = params.get("waitMs", 5000)
    is_daemon = bool(params.get("isDaemon", False))
    tool_summary = params.get("toolSummary") or ""

    if not isinstance(command_line, str) or not command_line.strip():
        raise ValueError("CommandLine must be a non-empty string.")
    if not isinstance(cwd, str) or not cwd.startswith("/"):
        raise ValueError("Working directory must be an absolute Linux path.")
    if not os.path.isdir(cwd):
        raise ValueError(f"Working directory does not exist: {cwd}")

    wait_sec = max(0.05, min(10.0, float(wait_ms) / 1000.0))

    with tasks_lock:
        evict_finished_tasks()
        next_task_num += 1
        task_id = f"task-{next_task_num}"

    argv = build_shell_argv(command_line, cwd)
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=0,
        start_new_session=True,
    )
    task = CommandTask(task_id, command_line, cwd, is_daemon, tool_summary, proc)

    with tasks_lock:
        tasks[task_id] = task
        active_task_count = sum(1 for t in tasks.values() if not t.done.is_set())
        count = active_task_count
    notify_active_tasks(count)

    finished = task.done.wait(timeout=wait_sec)
    output, truncated = task.output_text()

    if finished:
        with tasks_lock:
            tasks.pop(task_id, None)
            active_task_count = sum(1 for t in tasks.values() if not t.done.is_set())
            count = active_task_count
        notify_active_tasks(count)
        return {
            "status": "exited",
            "exitCode": task.exit_code,
            "elapsedSeconds": task.elapsed_seconds(),
            "output": output,
            "truncated": truncated,
        }

    return {
        "status": "running",
        "taskId": task_id,
        "isDaemon": is_daemon,
        "toolSummary": tool_summary,
        "elapsedSeconds": task.elapsed_seconds(),
        "output": output,
        "truncated": truncated,
    }


def handle_manage_task(params):
    action = params.get("action")
    task_id = params.get("taskId")
    user_input = params.get("input")

    if action == "list":
        with tasks_lock:
            items = [
                {
                    "taskId": t.task_id,
                    "status": t.status_str(),
                    "exitCode": t.exit_code,
                    "isDaemon": t.is_daemon,
                    "toolSummary": t.tool_summary,
                    "elapsedSeconds": t.elapsed_seconds(),
                    "commandLine": t.command_line,
                }
                for t in tasks.values()
            ]
        return {"action": "list", "tasks": items}

    if not isinstance(task_id, str) or not task_id:
        raise ValueError(f"TaskId is required for Action={action}.")

    with tasks_lock:
        task = tasks.get(task_id)
    if task is None:
        raise ValueError(f"Unknown TaskId on this target: {task_id}")

    if action == "status":
        output, truncated = task.output_text()
        return {
            "action": "status",
            "taskId": task.task_id,
            "status": task.status_str(),
            "exitCode": task.exit_code,
            "isDaemon": task.is_daemon,
            "toolSummary": task.tool_summary,
            "elapsedSeconds": task.elapsed_seconds(),
            "output": output,
            "truncated": truncated,
        }

    if action == "send_input":
        if not isinstance(user_input, str):
            raise ValueError("Input is required for Action=send_input.")
        if task.done.is_set():
            raise ValueError(f"Task {task_id} has already finished (exitCode={task.exit_code}).")
        try:
            if task.proc.stdin is None or task.proc.stdin.closed:
                raise ValueError(f"Task {task_id} stdin is closed.")
            task.proc.stdin.write(user_input.encode("utf-8"))
            task.proc.stdin.flush()
        except BrokenPipeError:
            task.done.wait(timeout=0.5)
        else:
            task.done.wait(timeout=0.25)
        output, truncated = task.output_text()
        return {
            "action": "send_input",
            "taskId": task.task_id,
            "status": task.status_str(),
            "exitCode": task.exit_code,
            "elapsedSeconds": task.elapsed_seconds(),
            "output": output,
            "truncated": truncated,
        }

    if action == "kill":
        task.kill()
        output, truncated = task.output_text()
        with tasks_lock:
            tasks.pop(task_id, None)
            global active_task_count
            active_task_count = sum(1 for t in tasks.values() if not t.done.is_set())
            count = active_task_count
        notify_active_tasks(count)
        return {
            "action": "kill",
            "taskId": task.task_id,
            "status": task.status_str(),
            "exitCode": task.exit_code,
            "elapsedSeconds": task.elapsed_seconds(),
            "output": output,
            "truncated": truncated,
        }

    raise ValueError(f"Unsupported Action: {action}")


def cleanup_all_tasks():
    with tasks_lock:
        remaining = list(tasks.values())
    for task in remaining:
        try:
            task.kill()
        except Exception:
            pass


atexit.register(cleanup_all_tasks)


HANDLERS = {
    "ping": lambda _params: {},
    "initialize": lambda _params: {
        "ok": True,
        "pid": os.getpid(),
        "python": sys.version.split()[0],
        "sessionDir": os.environ.get("AGY_SSH_SESSION_DIR", ""),
    },
    "set_cwd": handle_set_cwd,
    "read_file": handle_read_file,
    "write_file": handle_write_file,
    "edit_file": handle_edit_file,
    "run_command": handle_run_command,
    "manage_task": handle_manage_task,
}


def dispatch(line):
    line = line.strip()
    if not line:
        return
    try:
        msg = json.loads(line)
    except Exception:
        send_error(None, -32700, "Parse error")
        return
    if not isinstance(msg, dict) or not isinstance(msg.get("method"), str):
        send_error(msg.get("id") if isinstance(msg, dict) else None, -32600, "Invalid request")
        return
    req_id = msg.get("id")
    method = msg["method"]
    params = msg.get("params") or {}
    if req_id is None:
        return
    handler = HANDLERS.get(method)
    if handler is None:
        send_error(req_id, -32601, f"Method not found: {method}")
        return
    try:
        result = handler(params)
        send_result(req_id, result)
    except Exception as exc:
        send_error(req_id, -32000, str(exc))


def main():
    while True:
        line = sys.stdin.readline()
        if not line:
            break
        dispatch(line)
    cleanup_all_tasks()


if __name__ == "__main__":
    main()
