import atexit
import base64
import json
import os
import queue
import signal
import subprocess
import sys
import tempfile
import threading
import time

DEFAULT_READ_LIMIT = 2000
MAX_READ_BYTES = 256 * 1024
MAX_MEDIA_BYTES = 16 * 1024 * 1024
MAX_BASH_OUTPUT_BYTES = 512 * 1024

write_lock = threading.Lock()
procs_lock = threading.Lock()
active_procs = set()
read_files = {}  # realpath -> (mtime_ns, size)

ENTER_SERVER_SHELL = "\n".join([
    "set -eu",
    'mapfile -d "" -t server_environment < "$1"',
    'if (( ${#server_environment[@]} > 0 )); then export "${server_environment[@]}"; fi',
    'exec /bin/bash --login -c "$2"',
])


def configure_stdio():
    try:
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def send_json(obj):
    line = json.dumps(obj, ensure_ascii=False) + "\n"
    with write_lock:
        sys.stdout.write(line)
        sys.stdout.flush()


def send_result(req_id, result):
    send_json({"jsonrpc": "2.0", "id": req_id, "result": result})


def send_error(req_id, code, message):
    send_json({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})


def sh_quote(value):
    return "'" + value.replace("'", "'\\''") + "'"


def file_signature(path):
    st = os.stat(path)
    return (st.st_mtime_ns, st.st_size)


def detect_media(header):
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
    return None


def handle_set_cwd(params):
    path = params.get("path")
    if not isinstance(path, str) or not path.startswith("/"):
        raise ValueError("Working directory must be an absolute Linux path.")
    if not os.path.exists(path):
        raise ValueError(f"Directory does not exist: {path}")
    if not os.path.isdir(path):
        raise ValueError(f"Path is not a directory: {path}")
    return {"path": os.path.realpath(path)}


def handle_read(params):
    path = params.get("path")
    offset = params.get("offset")
    limit = params.get("limit")

    if not isinstance(path, str) or not path.startswith("/"):
        raise ValueError("Path must be an absolute Linux path.")
    if not os.path.exists(path):
        raise ValueError(f"File does not exist: {path}")
    if os.path.isdir(path):
        raise ValueError(f"Path is a directory, not a file: {path}")
    if offset is not None and (not isinstance(offset, int) or offset < 1):
        raise ValueError("offset must be an integer >= 1.")
    if limit is not None and (not isinstance(limit, int) or limit < 1):
        raise ValueError("limit must be an integer >= 1.")

    real_path = os.path.realpath(path)
    sig = file_signature(real_path)
    size = sig[1]

    with open(real_path, "rb") as f:
        header = f.read(16)

    media = detect_media(header)
    if media is not None:
        kind, mime_type = media
        if size > MAX_MEDIA_BYTES:
            raise ValueError(f"File exceeds {MAX_MEDIA_BYTES // (1024 * 1024)} MiB limit ({size} bytes).")
        with open(real_path, "rb") as f:
            data = f.read()
        read_files[real_path] = sig
        return {
            "kind": kind,
            "mimeType": mime_type,
            "dataBase64": base64.b64encode(data).decode("ascii"),
            "path": real_path,
        }

    with open(real_path, "rb") as f:
        sample = f.read(8192)
    if b"\x00" in sample:
        raise ValueError(f"Cannot read binary file as text: {path}")

    with open(real_path, "rb") as f:
        raw = f.read()

    read_files[real_path] = sig

    if len(raw) == 0:
        return {
            "kind": "text",
            "text": f"File exists but has empty contents: {path}",
        }

    text = raw.decode("utf-8", errors="replace")
    lines = text.splitlines()
    total_lines = len(lines)

    start_line = offset if offset is not None else 1
    max_lines = limit if limit is not None else DEFAULT_READ_LIMIT

    if start_line > total_lines:
        return {
            "kind": "text",
            "text": f"Offset {start_line} is beyond end of file ({total_lines} lines).",
        }

    end_line = min(total_lines, start_line + max_lines - 1)
    out_lines = []
    used_bytes = 0
    truncated_by_bytes = False
    actual_end = start_line - 1

    for idx in range(start_line, end_line + 1):
        formatted = f"{idx:>6}\t{lines[idx - 1]}"
        encoded_len = len(formatted.encode("utf-8")) + 1
        if out_lines and used_bytes + encoded_len > MAX_READ_BYTES:
            truncated_by_bytes = True
            break
        out_lines.append(formatted)
        used_bytes += encoded_len
        actual_end = idx

    body = "\n".join(out_lines)
    if truncated_by_bytes:
        body += f"\n[Output truncated at {MAX_READ_BYTES} bytes (line {actual_end} of {total_lines}); pass offset={actual_end + 1} to continue]"
    elif actual_end < total_lines and limit is None:
        body += f"\n[Showing lines {start_line}-{actual_end} of {total_lines}; pass offset={actual_end + 1} to continue]"

    return {"kind": "text", "text": body}


def ensure_file_was_read(path, action):
    real_path = os.path.realpath(path)
    recorded = read_files.get(real_path)
    if recorded is None:
        raise ValueError(
            f"File has not been read yet in this SSH session. Call Read_remote_ssh on {path} before {action}."
        )
    current = file_signature(real_path)
    if current != recorded:
        raise ValueError(
            f"File has changed on disk since it was last read. Call Read_remote_ssh on {path} again before {action}."
        )
    return real_path


def atomic_write(path, data, mode=None):
    parent = os.path.dirname(path) or "/"
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".claude-ssh-", dir=parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        if mode is not None:
            os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def handle_write(params):
    path = params.get("path")
    content = params.get("content")

    if not isinstance(path, str) or not path.startswith("/"):
        raise ValueError("Path must be an absolute Linux path.")
    if not isinstance(content, str):
        raise ValueError("content must be a string.")
    if os.path.isdir(path):
        raise ValueError(f"Path is a directory: {path}")

    existed = os.path.exists(path)
    existing_mode = None
    target_path = path
    if existed:
        target_path = ensure_file_was_read(path, "overwriting with Write_remote_ssh")
        existing_mode = os.stat(target_path).st_mode

    data = content.encode("utf-8")
    atomic_write(target_path, data, mode=existing_mode)
    real_path = os.path.realpath(target_path)
    read_files[real_path] = file_signature(real_path)
    verb = "updated" if existed else "created"
    return {"text": f"File {verb} successfully at: {path} ({len(data)} bytes)"}


def handle_edit(params):
    path = params.get("path")
    old_string = params.get("old_string")
    new_string = params.get("new_string")
    replace_all = bool(params.get("replace_all", False))

    if not isinstance(path, str) or not path.startswith("/"):
        raise ValueError("Path must be an absolute Linux path.")
    if not isinstance(old_string, str) or len(old_string) == 0:
        raise ValueError("old_string must be a non-empty string.")
    if not isinstance(new_string, str):
        raise ValueError("new_string must be a string.")
    if old_string == new_string:
        raise ValueError("new_string must be different from old_string.")
    if not os.path.exists(path):
        raise ValueError(f"File does not exist: {path}")
    if os.path.isdir(path):
        raise ValueError(f"Path is a directory: {path}")

    real_path = ensure_file_was_read(path, "editing with Edit_remote_ssh")
    with open(real_path, "rb") as f:
        raw = f.read()
    if b"\x00" in raw[:8192]:
        raise ValueError(f"Cannot edit binary file: {path}")

    original = raw.decode("utf-8")
    count = original.count(old_string)
    if count == 0:
        raise ValueError(f"String to replace not found in file: {path}")
    if count > 1 and not replace_all:
        raise ValueError(
            f"Found {count} matches of old_string in {path}. Provide more surrounding context to make it unique, or set replace_all=true."
        )

    if replace_all:
        updated = original.replace(old_string, new_string)
        replaced = count
    else:
        updated = original.replace(old_string, new_string, 1)
        replaced = 1

    existing_mode = os.stat(real_path).st_mode
    atomic_write(real_path, updated.encode("utf-8"), mode=existing_mode)
    read_files[real_path] = file_signature(real_path)
    return {
        "text": f"The file {path} has been updated ({replaced} replacement(s)).",
    }


def kill_process_group(proc):
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except Exception:
        try:
            proc.terminate()
        except Exception:
            pass
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return
        time.sleep(0.05)
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    try:
        proc.wait(timeout=1.5)
    except Exception:
        pass


def read_bounded(stream, max_bytes):
    chunks = []
    total = 0
    truncated = False
    try:
        while True:
            data = stream.read(4096)
            if not data:
                break
            if total + len(data) <= max_bytes:
                chunks.append(data)
                total += len(data)
            else:
                truncated = True
                combined = b"".join(chunks) + data
                tail = combined[-max_bytes:]
                chunks = [tail]
                total = len(tail)
    except Exception:
        pass
    return b"".join(chunks), truncated


def handle_bash(params):
    command = params.get("command")
    cwd = params.get("cwd")
    timeout_ms = params.get("timeout", 90000)

    if not isinstance(command, str) or not command.strip():
        raise ValueError("command must be a non-empty string.")
    if not isinstance(cwd, str) or not cwd.startswith("/"):
        raise ValueError("Working directory must be an absolute Linux path.")
    if not os.path.isdir(cwd):
        raise ValueError(f"Working directory does not exist: {cwd}")

    timeout_sec = max(1.0, min(600.0, float(timeout_ms) / 1000.0))
    script = "\n".join([
        "unset SSH_CONNECTION SSH_CLIENT SSH_TTY SSH_AUTH_SOCK SSH_AGENT_PID",
        "unset ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN CLAUDE_CODE_OAUTH_TOKEN CLAUDE_CODE_SESSION_ACCESS_TOKEN CLAUDE_API_KEY",
        "unset OPENAI_API_KEY CODEX_API_KEY CHATGPT_AUTH_TOKEN",
        "cd -- " + sh_quote(cwd) + " || exit",
        "{",
        command,
        "}",
    ])
    env_file = os.environ["SSH_MCP_BASH_ENV"]
    argv = ["/usr/bin/env", "-i", "/bin/bash", "-c", ENTER_SERVER_SHELL, "_", env_file, script]

    proc = subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
        start_new_session=True,
    )
    with procs_lock:
        active_procs.add(proc)

    stdout_holder = [b"", False]
    stderr_holder = [b"", False]

    def read_out():
        stdout_holder[0], stdout_holder[1] = read_bounded(proc.stdout, MAX_BASH_OUTPUT_BYTES)

    def read_err():
        stderr_holder[0], stderr_holder[1] = read_bounded(proc.stderr, MAX_BASH_OUTPUT_BYTES)

    t_out = threading.Thread(target=read_out, daemon=True)
    t_err = threading.Thread(target=read_err, daemon=True)
    t_out.start()
    t_err.start()

    timed_out = False
    try:
        exit_code = proc.wait(timeout=timeout_sec)
    except subprocess.TimeoutExpired:
        timed_out = True
        kill_process_group(proc)
        exit_code = proc.poll()
        if exit_code is None:
            exit_code = -1
    finally:
        with procs_lock:
            active_procs.discard(proc)

    t_out.join(timeout=2.0)
    t_err.join(timeout=2.0)

    stdout_text = stdout_holder[0].decode("utf-8", errors="replace")
    stderr_text = stderr_holder[0].decode("utf-8", errors="replace")
    return {
        "stdout": stdout_text,
        "stderr": stderr_text,
        "exitCode": exit_code,
        "timedOut": timed_out,
        "truncated": bool(stdout_holder[1] or stderr_holder[1]),
    }


def cleanup_all():
    with procs_lock:
        remaining = list(active_procs)
    for proc in remaining:
        try:
            kill_process_group(proc)
        except Exception:
            pass


atexit.register(cleanup_all)


HANDLERS = {
    "ping": lambda _params: {},
    "initialize": lambda _params: {
        "ok": True,
        "pid": os.getpid(),
        "python": sys.version.split()[0],
        "sessionDir": os.environ.get("SSH_MCP_SESSION_DIR", ""),
    },
    "set_cwd": handle_set_cwd,
    "read": handle_read,
    "write": handle_write,
    "edit": handle_edit,
    "bash": handle_bash,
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


def _handle_term_signal(_signum, _frame):
    cleanup_all()
    os._exit(0)


def main():
    configure_stdio()
    signal.signal(signal.SIGTERM, _handle_term_signal)
    signal.signal(signal.SIGHUP, _handle_term_signal)
    work_queue = queue.Queue()

    def worker():
        while True:
            item = work_queue.get()
            if item is None:
                return
            try:
                dispatch(item)
            finally:
                work_queue.task_done()

    worker_thread = threading.Thread(target=worker, daemon=True)
    worker_thread.start()

    while True:
        line = sys.stdin.readline()
        if not line:
            break
        work_queue.put(line)

    cleanup_all()
    os._exit(0)


if __name__ == "__main__":
    main()
