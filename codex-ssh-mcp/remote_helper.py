import atexit
import base64
import codecs
import errno
import fcntl
import json
import os
import pty
import queue
import random
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time

MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_OUTPUT_BYTES = 1024 * 1024
MAX_SESSIONS = 64

write_lock = threading.Lock()
sessions_lock = threading.Lock()
sessions = {}
next_session_id = random.randint(100000, 999999999)

ENTER_SHELL = "\n".join([
    "set -e",
    'mapfile -d "" -t server_environment < "$1"',
    'if (( ${#server_environment[@]} > 0 )); then export "${server_environment[@]}"; fi',
    'shell=$2',
    'if [[ -z "$shell" ]]; then shell=$SHELL; fi',
    'if [[ -z "$shell" ]]; then shell=/bin/bash; fi',
    'exec "$shell" "$3" "$4"',
])

UNICODE_TRANSLATION = str.maketrans({
    "\u2010": "-",
    "\u2011": "-",
    "\u2012": "-",
    "\u2013": "-",
    "\u2014": "-",
    "\u2015": "-",
    "\u2212": "-",
    "\u2018": "'",
    "\u2019": "'",
    "\u201a": "'",
    "\u201b": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u201e": '"',
    "\u201f": '"',
    "\u00a0": " ",
    "\u2002": " ",
    "\u2003": " ",
    "\u2004": " ",
    "\u2005": " ",
    "\u2006": " ",
    "\u2007": " ",
    "\u2008": " ",
    "\u2009": " ",
    "\u200a": " ",
    "\u202f": " ",
    "\u205f": " ",
    "\u3000": " ",
})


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


def notify_active_processes(count):
    send_json({"jsonrpc": "2.0", "method": "codex/activeProcesses", "params": {"count": count}})


def current_active_count():
    return sum(1 for s in sessions.values() if not s.done.is_set())


def sh_quote(value):
    return "'" + value.replace("'", "'\\''") + "'"


def normalize_unicode(text):
    return text.strip().translate(UNICODE_TRANSLATION)


def handle_set_cwd(params):
    path = params.get("path")
    if not isinstance(path, str) or not path.startswith("/"):
        raise ValueError("Working directory must be an absolute Linux path.")
    if not os.path.exists(path):
        raise ValueError(f"Directory does not exist: {path}")
    if not os.path.isdir(path):
        raise ValueError(f"Path is not a directory: {path}")
    return {"path": os.path.realpath(path)}


class CommandSession:
    def __init__(self, session_id, proc, tty, master_fd=None):
        self.session_id = session_id
        self.proc = proc
        self.tty = tty
        self.master_fd = master_fd
        self.fd_lock = threading.Lock()
        self.buf_lock = threading.Lock()
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.output_chunks = []
        self.output_bytes = 0
        self.cap_reached = False
        self.exit_code = None
        self.done = threading.Event()
        self.reader = threading.Thread(target=self._read_loop, daemon=True)
        self.reader.start()

    def _append_bytes(self, data):
        if not data:
            return
        text = self.decoder.decode(data, final=False)
        if not text:
            return
        with self.buf_lock:
            encoded_len = len(data)
            if self.output_bytes + encoded_len <= MAX_OUTPUT_BYTES:
                self.output_chunks.append(text)
                self.output_bytes += encoded_len
            else:
                self.cap_reached = True
                combined = "".join(self.output_chunks) + text
                # Keep tail within approximate char budget matching MAX_OUTPUT_BYTES.
                tail = combined[-MAX_OUTPUT_BYTES:]
                self.output_chunks = [tail]
                self.output_bytes = len(tail.encode("utf-8", errors="ignore"))

    def _read_loop(self):
        try:
            if self.tty:
                while True:
                    fd = self.master_fd
                    if fd is None:
                        break
                    try:
                        data = os.read(fd, 4096)
                    except OSError as exc:
                        if exc.errno in (errno.EIO, errno.EBADF):
                            break
                        break
                    if not data:
                        break
                    self._append_bytes(data)
            else:
                stream = self.proc.stdout
                while True:
                    data = stream.read(4096)
                    if not data:
                        break
                    self._append_bytes(data)
        except Exception:
            pass
        finally:
            tail = self.decoder.decode(b"", final=True)
            if tail:
                with self.buf_lock:
                    self.output_chunks.append(tail)
            if self.tty:
                self._close_master()
            try:
                rc = self.proc.wait()
            except Exception:
                rc = -1
            self.exit_code = rc
            self.done.set()
            with sessions_lock:
                count = current_active_count()
            notify_active_processes(count)

    def _close_master(self):
        with self.fd_lock:
            fd = self.master_fd
            self.master_fd = None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    def write_chars(self, chars):
        if not self.tty:
            raise ValueError("This command has no interactive stdin. Use tty=true when starting an interactive command.")
        if self.done.is_set():
            return
        data = chars.encode("utf-8")
        with self.fd_lock:
            fd = self.master_fd
            if fd is None:
                return
            view = memoryview(data)
            written = 0
            while written < len(view):
                try:
                    n = os.write(fd, view[written:])
                except OSError as exc:
                    if exc.errno in (errno.EIO, errno.EPIPE, errno.EBADF):
                        return
                    raise
                if n <= 0:
                    break
                written += n

    def drain_output(self):
        with self.buf_lock:
            text = "".join(self.output_chunks)
            self.output_chunks = []
            self.output_bytes = 0
            cap_reached = self.cap_reached
            self.cap_reached = False
        return text, cap_reached

    def terminate(self):
        if not self.done.is_set():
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
        self._close_master()


def evict_completed_sessions():
    if len(sessions) < MAX_SESSIONS:
        return
    completed = [sid for sid, sess in sessions.items() if sess.done.is_set()]
    for sid in completed:
        del sessions[sid]
        if len(sessions) < MAX_SESSIONS:
            return
    if len(sessions) >= MAX_SESSIONS:
        raise ValueError("Too many command sessions on this target. Wait for a running command to finish.")


def build_shell_argv(cmd, cwd, shell, login, tty):
    script = "\n".join([
        "unset SSH_CONNECTION SSH_CLIENT SSH_TTY SSH_AUTH_SOCK SSH_AGENT_PID",
        "unset OPENAI_API_KEY CODEX_API_KEY CHATGPT_AUTH_TOKEN",
        "unset ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN CLAUDE_CODE_OAUTH_TOKEN CLAUDE_CODE_SESSION_ACCESS_TOKEN CLAUDE_API_KEY",
        "cd -- " + sh_quote(cwd) + " || exit",
        cmd,
    ])
    env_file = os.environ["SSH_MCP_BASH_ENV"]
    argv = ["/usr/bin/env", "-i"]
    if tty:
        argv.append("TERM=xterm-256color")
    argv.extend([
        "/bin/bash",
        "-c",
        ENTER_SHELL,
        "_",
        env_file,
        shell or "",
        "-c" if login is False else "-lc",
        script,
    ])
    return argv


def make_ctty_preexec():
    def _preexec():
        os.setsid()
        try:
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)
        except Exception:
            pass
    return _preexec


def handle_exec_command(params):
    global next_session_id
    cmd = params.get("cmd")
    cwd = params.get("cwd")
    shell = params.get("shell")
    login = params.get("login", True)
    tty = bool(params.get("tty", False))
    yield_ms = params.get("yieldMs", 10000)

    if not isinstance(cmd, str) or not cmd:
        raise ValueError("cmd must be a non-empty string.")
    if not isinstance(cwd, str) or not cwd.startswith("/"):
        raise ValueError("Working directory must be an absolute Linux path.")
    if not os.path.isdir(cwd):
        raise ValueError(f"Working directory does not exist: {cwd}")

    yield_sec = max(0.001, min(30.0, float(yield_ms) / 1000.0))
    argv = build_shell_argv(cmd, cwd, shell, login, tty)

    with sessions_lock:
        evict_completed_sessions()
        next_session_id += 1
        session_id = next_session_id

    if tty:
        master_fd, slave_fd = pty.openpty()
        try:
            winsize = struct.pack("HHHH", 40, 120, 0, 0)
            fcntl.ioctl(slave_fd, termios.TIOCSWINSZ, winsize)
        except Exception:
            pass
        try:
            proc = subprocess.Popen(
                argv,
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                close_fds=True,
                preexec_fn=make_ctty_preexec(),
            )
        except Exception:
            os.close(master_fd)
            os.close(slave_fd)
            raise
        os.close(slave_fd)
        session = CommandSession(session_id, proc, tty=True, master_fd=master_fd)
    else:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
            start_new_session=True,
        )
        session = CommandSession(session_id, proc, tty=False)

    with sessions_lock:
        sessions[session_id] = session
        count = current_active_count()
    notify_active_processes(count)

    finished = session.done.wait(timeout=yield_sec)
    output, cap_reached = session.drain_output()
    if finished:
        with sessions_lock:
            sessions.pop(session_id, None)
            count = current_active_count()
        notify_active_processes(count)
        return {
            "status": "exited",
            "exitCode": session.exit_code,
            "output": output,
            "capReached": cap_reached,
        }
    return {
        "status": "running",
        "sessionId": session_id,
        "output": output,
        "capReached": cap_reached,
    }


def handle_write_stdin(params):
    session_id = params.get("sessionId")
    chars = params.get("chars")
    yield_ms = params.get("yieldMs", 250)

    if not isinstance(session_id, int):
        raise ValueError("sessionId must be an integer.")
    yield_sec = max(0.001, min(30.0, float(yield_ms) / 1000.0))

    with sessions_lock:
        session = sessions.get(session_id)
    if session is None:
        raise ValueError("Unknown command session ID for this target and connection.")

    if chars and not session.done.is_set():
        session.write_chars(chars)

    finished = session.done.wait(timeout=yield_sec)
    output, cap_reached = session.drain_output()
    if finished:
        with sessions_lock:
            sessions.pop(session_id, None)
            count = current_active_count()
        notify_active_processes(count)
        return {
            "status": "exited",
            "exitCode": session.exit_code,
            "output": output,
            "capReached": cap_reached,
        }
    return {
        "status": "running",
        "sessionId": session_id,
        "output": output,
        "capReached": cap_reached,
    }


def handle_terminate_session(params):
    session_id = params.get("sessionId")
    if not isinstance(session_id, int):
        return {"ok": False}
    with sessions_lock:
        session = sessions.pop(session_id, None)
    if session is not None:
        session.terminate()
    with sessions_lock:
        count = current_active_count()
    notify_active_processes(count)
    return {"ok": True}


def detect_image_mime(data):
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    raise ValueError("The remote file is not a supported PNG, JPEG, GIF or WebP image.")


def handle_view_image(params):
    path = params.get("path")
    if not isinstance(path, str) or not path.startswith("/"):
        raise ValueError("Path must be an absolute Linux path.")
    if not os.path.isfile(path):
        raise ValueError("The image path must point to a regular file.")
    size = os.path.getsize(path)
    if size > MAX_FILE_BYTES:
        raise ValueError("Image exceeds 16 MiB.")
    with open(path, "rb") as f:
        data = f.read()
    mime_type = detect_image_mime(data)
    return {
        "mimeType": mime_type,
        "dataBase64": base64.b64encode(data).decode("ascii"),
    }


# ---------- Codex apply_patch engine ----------

def parse_codex_patch(patch_text):
    raw_lines = patch_text.strip().splitlines()
    if len(raw_lines) < 2 or raw_lines[0].strip() != "*** Begin Patch" or raw_lines[-1].strip() != "*** End Patch":
        raise ValueError("Invalid patch: must start with '*** Begin Patch' and end with '*** End Patch'.")

    lines = raw_lines[1:-1]
    ops = []
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]
        if line.startswith("*** Add File: "):
            path = line[len("*** Add File: "):].strip()
            if not path:
                raise ValueError("Add File directive is missing a path.")
            i += 1
            added = []
            while i < n and not lines[i].startswith("*** "):
                if not lines[i].startswith("+"):
                    raise ValueError(f"Add File line for '{path}' must start with '+': {lines[i]!r}")
                added.append(lines[i][1:])
                i += 1
            ops.append({"type": "add", "path": path, "lines": added})
        elif line.startswith("*** Delete File: "):
            path = line[len("*** Delete File: "):].strip()
            if not path:
                raise ValueError("Delete File directive is missing a path.")
            i += 1
            ops.append({"type": "delete", "path": path})
        elif line.startswith("*** Update File: "):
            path = line[len("*** Update File: "):].strip()
            if not path:
                raise ValueError("Update File directive is missing a path.")
            i += 1
            move_to = None
            if i < n and lines[i].startswith("*** Move to: "):
                move_to = lines[i][len("*** Move to: "):].strip()
                if not move_to:
                    raise ValueError(f"Move to directive for '{path}' is missing a destination path.")
                i += 1

            chunks = []
            while i < n and not (
                lines[i].startswith("*** Add File: ")
                or lines[i].startswith("*** Delete File: ")
                or lines[i].startswith("*** Update File: ")
            ):
                if lines[i] == "@@" or lines[i].startswith("@@ "):
                    change_context = lines[i][3:] if lines[i].startswith("@@ ") else None
                    i += 1
                elif not chunks and (lines[i] == "" or lines[i][0] in (" ", "+", "-")):
                    change_context = None
                else:
                    raise ValueError(f"Expected '@@' chunk header in Update File '{path}', got: {lines[i]!r}")

                old_lines = []
                new_lines = []
                is_eof = False
                saw_line = False

                while i < n:
                    cur = lines[i]
                    if cur == "*** End of File":
                        is_eof = True
                        i += 1
                        break
                    if (
                        cur == "@@"
                        or cur.startswith("@@ ")
                        or cur.startswith("*** Add File: ")
                        or cur.startswith("*** Delete File: ")
                        or cur.startswith("*** Update File: ")
                    ):
                        break
                    if cur == "":
                        old_lines.append("")
                        new_lines.append("")
                        saw_line = True
                    elif cur[0] == " ":
                        old_lines.append(cur[1:])
                        new_lines.append(cur[1:])
                        saw_line = True
                    elif cur[0] == "-":
                        old_lines.append(cur[1:])
                        saw_line = True
                    elif cur[0] == "+":
                        new_lines.append(cur[1:])
                        saw_line = True
                    else:
                        raise ValueError(f"Unexpected line in Update File '{path}': {cur!r}")
                    i += 1

                if not saw_line:
                    raise ValueError(f"Empty hunk in Update File '{path}'.")
                chunks.append({
                    "change_context": change_context,
                    "old_lines": old_lines,
                    "new_lines": new_lines,
                    "is_eof": is_eof,
                })

            if not chunks and move_to is None:
                raise ValueError(f"Update File '{path}' has no hunks and no Move to directive.")
            ops.append({"type": "update", "path": path, "move_to": move_to, "chunks": chunks})
        else:
            raise ValueError(f"Unexpected patch directive: {line!r}")

    if not ops:
        raise ValueError("Patch contains no file operations.")
    return ops


def seek_sequence(lines, pattern, start, eof=False):
    if not pattern:
        return start
    pat_len = len(pattern)
    if pat_len > len(lines):
        return None

    search_starts = []
    if eof and len(lines) >= pat_len:
        eof_pos = len(lines) - pat_len
        search_starts.append(eof_pos)
    if start not in search_starts:
        search_starts.append(start)

    matchers = (
        lambda a, b: a == b,
        lambda a, b: a.rstrip() == b.rstrip(),
        lambda a, b: a.strip() == b.strip(),
        lambda a, b: normalize_unicode(a) == normalize_unicode(b),
    )

    for matcher in matchers:
        for begin in search_starts:
            max_i = len(lines) - pat_len
            if begin > max_i:
                continue
            for idx in range(begin, max_i + 1):
                if all(matcher(lines[idx + k], pattern[k]) for k in range(pat_len)):
                    return idx
    return None


def apply_chunks_to_text(original_text, chunks, path_label):
    original_lines = original_text.split("\n")
    if original_lines and original_lines[-1] == "":
        original_lines.pop()

    replacements = []
    line_index = 0

    for chunk in chunks:
        ctx = chunk["change_context"]
        if ctx is not None:
            found_ctx = seek_sequence(original_lines, [ctx], line_index, eof=False)
            if found_ctx is None:
                raise ValueError(f"Failed to find context '{ctx}' in {path_label}")
            line_index = found_ctx + 1

        old_lines = chunk["old_lines"]
        new_lines = chunk["new_lines"]
        is_eof = chunk["is_eof"]

        if not old_lines:
            insertion_idx = len(original_lines)
            replacements.append((insertion_idx, 0, list(new_lines)))
            continue

        pattern = old_lines
        new_slice = new_lines
        found = seek_sequence(original_lines, pattern, line_index, eof=is_eof)
        if found is None and pattern and pattern[-1] == "":
            pattern = pattern[:-1]
            if new_slice and new_slice[-1] == "":
                new_slice = new_slice[:-1]
            found = seek_sequence(original_lines, pattern, line_index, eof=is_eof)

        if found is None:
            preview = "\n".join(old_lines[:5])
            raise ValueError(f"Failed to find expected lines in {path_label}:\n{preview}")

        replacements.append((found, len(pattern), list(new_slice)))
        line_index = found + len(pattern)

    replacements.sort(key=lambda item: item[0])
    result_lines = list(original_lines)
    for start_idx, old_len, new_slice in reversed(replacements):
        result_lines[start_idx:start_idx + old_len] = new_slice

    if not result_lines:
        return ""
    return "\n".join(result_lines) + "\n"


def atomic_write_bytes(path, data, mode=None):
    parent = os.path.dirname(path) or "/"
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".codex-patch-", dir=parent)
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


def handle_apply_patch(params):
    patch = params.get("patch")
    cwd = params.get("cwd")

    if not isinstance(patch, str) or not patch.strip():
        raise ValueError("patch must be a non-empty string.")
    if len(patch.encode("utf-8")) > MAX_FILE_BYTES:
        raise ValueError("Patch exceeds 16 MiB.")
    if not isinstance(cwd, str) or not cwd.startswith("/"):
        raise ValueError("Working directory must be an absolute Linux path.")

    ops = parse_codex_patch(patch)

    # Validate and stage every operation in memory before modifying disk.
    staged = {}      # abs_path -> None (deleted) | bytes (new contents)
    modes = {}       # abs_path -> st_mode
    summary_lines = []

    def resolve_path(p):
        if "\x00" in p or "\r" in p or "\n" in p:
            raise ValueError(f"Invalid path in patch: {p!r}")
        return os.path.normpath(os.path.join(cwd, p))

    def read_virtual(abs_path, label):
        if abs_path in staged:
            val = staged[abs_path]
            if val is None:
                raise ValueError(f"File was already deleted earlier in this patch: {label}")
            return val
        if not os.path.exists(abs_path):
            raise ValueError(f"Failed to read file to update: {label} (not found)")
        if os.path.isdir(abs_path):
            raise ValueError(f"Path is a directory, not a file: {label}")
        modes[abs_path] = os.stat(abs_path).st_mode
        with open(abs_path, "rb") as f:
            return f.read()

    for op in ops:
        kind = op["type"]
        abs_path = resolve_path(op["path"])

        if kind == "add":
            if os.path.isdir(abs_path):
                raise ValueError(f"Cannot add file over existing directory: {op['path']}")
            content_str = ("\n".join(op["lines"]) + "\n") if op["lines"] else ""
            staged[abs_path] = content_str.encode("utf-8")
            summary_lines.append(f"A {op['path']}")

        elif kind == "delete":
            if abs_path in staged:
                if staged[abs_path] is None:
                    raise ValueError(f"File already deleted: {op['path']}")
            else:
                if not os.path.exists(abs_path):
                    raise ValueError(f"Failed to delete file: {op['path']} (not found)")
                if os.path.isdir(abs_path):
                    raise ValueError(f"Cannot delete directory: {op['path']}")
            staged[abs_path] = None
            summary_lines.append(f"D {op['path']}")

        elif kind == "update":
            raw = read_virtual(abs_path, op["path"])
            if b"\x00" in raw[:8192]:
                raise ValueError(f"Cannot patch binary file: {op['path']}")
            original_text = raw.decode("utf-8")
            updated_text = apply_chunks_to_text(original_text, op["chunks"], op["path"]) if op["chunks"] else original_text
            updated_bytes = updated_text.encode("utf-8")

            move_to = op["move_to"]
            if move_to:
                dest_abs = resolve_path(move_to)
                if os.path.isdir(dest_abs):
                    raise ValueError(f"Cannot move file to existing directory: {move_to}")
                if abs_path in modes and dest_abs not in modes:
                    modes[dest_abs] = modes[abs_path]
                if dest_abs != abs_path:
                    staged[abs_path] = None
                staged[dest_abs] = updated_bytes
                summary_lines.append(f"M {move_to}")
            else:
                staged[abs_path] = updated_bytes
                summary_lines.append(f"M {op['path']}")

    # Commit staged changes to disk.
    for abs_path, data in staged.items():
        if data is None:
            if os.path.exists(abs_path):
                os.unlink(abs_path)
        else:
            atomic_write_bytes(abs_path, data, mode=modes.get(abs_path))

    return {
        "exitCode": 0,
        "output": "Success. Updated the following files:\n" + "\n".join(summary_lines) + "\n",
    }


def cleanup_all_sessions():
    with sessions_lock:
        remaining = list(sessions.values())
        sessions.clear()
    for sess in remaining:
        try:
            sess.terminate()
        except Exception:
            pass


atexit.register(cleanup_all_sessions)


HANDLERS = {
    "ping": lambda _params: {},
    "initialize": lambda _params: {
        "ok": True,
        "pid": os.getpid(),
        "python": sys.version.split()[0],
        "sessionDir": os.environ.get("SSH_MCP_SESSION_DIR", ""),
    },
    "set_cwd": handle_set_cwd,
    "exec_command": handle_exec_command,
    "write_stdin": handle_write_stdin,
    "terminate_session": handle_terminate_session,
    "apply_patch": handle_apply_patch,
    "view_image": handle_view_image,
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
    cleanup_all_sessions()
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

    cleanup_all_sessions()
    os._exit(0)


if __name__ == "__main__":
    main()
