import { readFileSync } from 'node:fs';
import { posix } from 'node:path';

const helperSource = readFileSync(new URL('./remote_helper.py', import.meta.url), 'utf8').replace(/\r\n/g, '\n');
const helperBytes = Buffer.from(helperSource, 'utf8');

const bootstrapPython = [
  'import os, sys',
  'n = int(sys.argv[1])',
  'buf = bytearray()',
  'while len(buf) < n:',
  '    chunk = os.read(0, n - len(buf))',
  '    if not chunk:',
  '        raise SystemExit(1)',
  '    buf.extend(chunk)',
  'p = os.path.join(os.environ["AGY_SSH_SESSION_DIR"], "remote_helper.py")',
  'with open(p, "wb") as f:',
  '    f.write(buf)',
  'exec(compile(bytes(buf), p, "exec"), {"__name__": "__main__", "__file__": p})',
].join('\n');

const text = value => ({ type: 'text', text: value });
const readHint = { readOnlyHint: true, openWorldHint: true };
const writeHint = { readOnlyHint: false, destructiveHint: true, openWorldHint: true };

export const gatewayName = 'agy-ssh-mcp';
export const gatewayVersion = '1.0.0';
export const instructionsFile = new URL('./AGENTS.md', import.meta.url);

export function defineTools(tool, target) {
  const remotePath = {
    type: 'string',
    minLength: 1,
    description: 'Remote Linux file path. Relative paths start at the target’s current working directory.',
  };
  return [
    tool(
      'read_file_remote_ssh',
      'Remote SSH version of Antigravity’s native read_file tool. Read the contents of a text, image, pdf, video, or audio file on the selected remote Linux server. Each text read returns at most 800 lines or 46080 bytes.',
      {
        target,
        Path: remotePath,
        StartLine: { type: 'integer', minimum: 1, description: 'Start line to read (1-based inclusive). Omit to read from the beginning of the file.' },
        EndLine: { type: 'integer', minimum: 1, description: 'End line to read (1-based inclusive). Omit to read until the end of the file, within the per-read limits.' },
        ByteOffset: { type: 'integer', minimum: 0, description: 'Byte offset into the line range. Use to continue reading when content is truncated by the byte limit.' },
      },
      ['target', 'Path'],
      readHint,
    ),
    tool(
      'write_file_remote_ssh',
      'Remote SSH version of Antigravity’s native write_file tool. Create a new file on the selected remote server with the given contents, or append to an existing file when Append is true. Parent directories are created automatically. Fails if the file already exists unless Overwrite or Append is true.',
      {
        target,
        Path: remotePath,
        Content: { type: 'string', description: 'The full contents to write to the file.' },
        Overwrite: { type: 'boolean', description: 'Whether to overwrite an existing file, replacing its entire contents.' },
        Append: { type: 'boolean', description: 'Whether to append Content to the end of the file (creating the file if it does not exist). Cannot be combined with Overwrite=true.' },
      },
      ['target', 'Path', 'Content'],
      writeHint,
    ),
    tool(
      'edit_file_remote_ssh',
      'Remote SSH version of Antigravity’s native edit_file tool. Edit an existing file on the selected remote server. Set Target and Replacement for one change, or Edits for multiple non-overlapping changes in one atomic call. Every occurrence of Target is replaced. If any edit fails, no edits are applied and every failing edit is reported.',
      {
        target,
        Path: remotePath,
        Target: { type: 'string', minLength: 1, description: 'The exact string to be replaced, including whitespace. Every occurrence in the file is replaced. Required unless Edits is set.' },
        Replacement: { type: 'string', description: 'The content to replace the Target with. Use an empty string to delete the Target. Required unless Edits is set.' },
        Edits: {
          type: 'array',
          description: 'Several edits to make in this file in one call, instead of Target and Replacement. Every Target is located in the file as it is before the call, so edits must not overlap or build on each other.',
          items: {
            type: 'object',
            properties: {
              Target: { type: 'string', minLength: 1, description: 'The exact string to be replaced, including whitespace. Every occurrence in the file is replaced.' },
              Replacement: { type: 'string', description: 'The content to replace this Target with. Use an empty string to delete it.' },
            },
            required: ['Target', 'Replacement'],
            additionalProperties: false,
          },
        },
      },
      ['target', 'Path'],
      writeHint,
    ),
    tool(
      'run_command_remote_ssh',
      'Remote SSH version of Antigravity’s native run_command tool. Execute a Linux Bash command on the selected remote server in its login shell environment starting in the target’s current working directory. Commands that do not finish within WaitMsBeforeAsync continue running in the background as tasks managed via manage_task_remote_ssh.',
      {
        target,
        CommandLine: { type: 'string', minLength: 1, description: 'The exact Linux Bash command line string to execute on the remote server.' },
        WaitMsBeforeAsync: { type: 'integer', minimum: 500, maximum: 10000, description: 'Milliseconds to wait for the command to finish before backgrounding it (500 to 10000).' },
        IsDaemon: { type: 'boolean', description: 'Set to true for long-running support processes meant to keep running in the background (e.g., dev servers, watchers).' },
        NotificationTimeoutSeconds: { type: 'integer', minimum: 1, description: 'Optional hint for long-running commands. Check background task status with manage_task_remote_ssh.' },
        toolSummary: { type: 'string', minLength: 1, description: 'Brief 2-5 word noun phrase describing the command task.' },
      },
      ['target', 'CommandLine', 'WaitMsBeforeAsync'],
      writeHint,
    ),
    tool(
      'manage_task_remote_ssh',
      'Remote SSH version of Antigravity’s native manage_task tool. Manage background tasks started by run_command_remote_ssh on the selected remote server: list running/recent tasks, check status and recent log output, send_input to a running task, or kill one.',
      {
        target,
        Action: { type: 'string', enum: ['list', 'status', 'send_input', 'kill'], description: 'Action to perform: list, status, send_input, or kill.' },
        TaskId: { type: 'string', minLength: 1, description: 'Task ID as reported by run_command_remote_ssh or list. Required for status, send_input, and kill.' },
        Input: { type: 'string', description: 'Input to deliver to the task stdin. Required for send_input.' },
      },
      ['target', 'Action'],
      writeHint,
    ),
  ];
}

export function parseTarget(entry, name, linuxPath) {
  let installRoot = null;
  if (entry.installRoot != null) {
    installRoot = linuxPath(entry.installRoot, name, 'installRoot');
    if (installRoot === '/') throw new Error(name + ' installRoot must be a dedicated directory.');
  }
  const projectDirSource = entry.projectDir ?? installRoot;
  if (projectDirSource == null) {
    throw new Error(name + ' requires projectDir (or installRoot) as an absolute Linux path.');
  }
  const projectDir = linuxPath(projectDirSource, name, 'projectDir');
  const pythonBinary = entry.pythonBinary != null ? linuxPath(entry.pythonBinary, name, 'pythonBinary') : null;
  return { installRoot, projectDir, binary: pythonBinary };
}

export function launchCommand(target, quote, captureServerShell) {
  const sharedEnvironment = [
    'HOME="$session/home"',
    'XDG_CONFIG_HOME="$session/config"',
    'XDG_CACHE_HOME="$session/cache"',
    'XDG_DATA_HOME="$session/data"',
    'TMPDIR="$session/tmp"',
    'PATH=/usr/local/bin:/usr/bin:/bin',
    'SHELL=/bin/bash',
    'LANG=C.UTF-8',
    'AGY_SSH_BASH_ENV="$session/bash.env"',
    'AGY_SSH_SESSION_DIR="$session"',
  ].join(' ');

  const rootLines = target.installRoot
    ? [
        'root=' + quote(target.installRoot + '/.' + gatewayName),
        'test "$(realpath -e ' + quote(target.installRoot) + ')" = ' + quote(target.installRoot),
        'mkdir -p -- "$root"',
        'test "$(realpath -e "$root")" = "$root"',
        'mkdir -p -- "$root/sessions"',
        'test "$(realpath -e "$root/sessions")" = "$root/sessions"',
      ]
    : [
        'root="$HOME/.' + gatewayName + '"',
        'mkdir -p -- "$root/sessions"',
      ];

  const pythonLines = target.binary
    ? [
        'python_bin=' + quote(target.binary),
        'if ! test -x "$python_bin"; then echo "AGY_SSH_NO_PYTHON3: $python_bin" >&2; exit 127; fi',
      ]
    : [
        'python_bin=$(PATH=/usr/local/bin:/usr/bin:/bin command -v python3 || true)',
        'if [ -z "$python_bin" ]; then echo "AGY_SSH_NO_PYTHON3" >&2; exit 127; fi',
      ];

  return [
    'set -eu',
    'umask 077',
    ...rootLines,
    ...pythonLines,
    'session=$(mktemp -d "$root/sessions/session-XXXXXX")',
    'trap \'rm -rf -- "$session"\' EXIT',
    'mkdir -- "$session/home" "$session/config" "$session/cache" "$session/data" "$session/tmp"',
    'BASH_ENV=/dev/null /bin/bash -c ' + quote(captureServerShell) + ' > "$session/bash.env"',
    'cd -- "$session"',
    '/usr/bin/env -i ' + sharedEnvironment + ' "$python_bin" -u -c ' + quote(bootstrapPython) + ' ' + helperBytes.length,
  ].join('\n');
}

export async function initialize(remote, version, signal) {
  remote.activeProcesses = 0;
  remote.onNotification = message => {
    if (message?.method === 'agy/activeTasks' && typeof message.params?.count === 'number') {
      remote.activeProcesses = Math.max(0, message.params.count);
      remote.onActivityChange?.();
    }
  };
  await new Promise((resolveWrite, rejectWrite) => {
    if (remote.closed || !remote.child.stdin.writable) {
      rejectWrite(new Error('The SSH connection closed before uploading the helper.'));
      return;
    }
    remote.child.stdin.write(helperBytes, error => {
      if (error) rejectWrite(error);
      else resolveWrite();
    });
  });
  const init = await remote.request('initialize', {
    clientInfo: { name: gatewayName, version },
  }, 25000, signal);
  if (!init?.ok) throw new Error('Could not initialize the remote agy helper.');
}

export function handleDisconnectedCall(name, args, target) {
  if (name !== 'manage_task_remote_ssh') return null;
  if (args.Action === 'list') {
    return { content: [text('target=' + target.alias + ' project=' + target.projectDir + '\nNo active background tasks on this target.')] };
  }
  throw new Error('No active SSH connection on this target, so task ' + (args.TaskId ?? '') + ' is no longer running.');
}

function formatTaskList(items) {
  if (!items.length) return 'No active or recent background tasks on this target.';
  return items.map(item => {
    const exit = item.exitCode == null ? '' : ' exitCode=' + item.exitCode;
    const daemon = item.isDaemon ? ' [daemon]' : '';
    return `${item.taskId} | ${item.status}${exit}${daemon} | ${item.elapsedSeconds}s | ${item.toolSummary || item.commandLine}`;
  }).join('\n');
}

function formatTaskStatus(res) {
  const header = [
    `TaskId: ${res.taskId}`,
    `Status: ${res.status}`,
    res.exitCode == null ? null : `ExitCode: ${res.exitCode}`,
    res.isDaemon ? 'Daemon: true' : null,
    res.toolSummary ? `Summary: ${res.toolSummary}` : null,
    `Elapsed: ${res.elapsedSeconds}s`,
    res.truncated ? 'Output truncated (retaining recent log).' : null,
  ].filter(Boolean).join('\n');
  return res.output ? `${header}\n\nOutput:\n${res.output}` : `${header}\n\n(No output yet.)`;
}

export async function call(remote, name, args, cwd, signal) {
  switch (name) {
    case 'SetWorkingDirectory_remote_ssh': {
      const directory = posix.resolve(cwd, args.path);
      const res = await remote.request('set_cwd', { path: directory }, 25000, signal);
      return { isError: false, content: [text(JSON.stringify({ stdout: res.path }))] };
    }
    case 'read_file_remote_ssh': {
      const resolved = posix.resolve(cwd, args.Path);
      const res = await remote.request('read_file', {
        path: resolved,
        startLine: args.StartLine,
        endLine: args.EndLine,
        byteOffset: args.ByteOffset,
      }, 90000, signal);
      if (res.kind === 'image') {
        return { content: [{ type: 'image', data: res.dataBase64, mimeType: res.mimeType }] };
      }
      if (res.kind === 'audio') {
        return { content: [{ type: 'audio', data: res.dataBase64, mimeType: res.mimeType }] };
      }
      if (res.kind === 'pdf' || res.kind === 'video') {
        return {
          content: [{
            type: 'resource',
            resource: { uri: 'file://' + resolved, mimeType: res.mimeType, blob: res.dataBase64 },
          }],
        };
      }
      return { content: [text(res.text)] };
    }
    case 'write_file_remote_ssh': {
      if (args.Append && args.Overwrite) {
        throw new Error('Append cannot be combined with Overwrite=true.');
      }
      const resolved = posix.resolve(cwd, args.Path);
      const res = await remote.request('write_file', {
        path: resolved,
        content: args.Content,
        overwrite: Boolean(args.Overwrite),
        append: Boolean(args.Append),
      }, 90000, signal);
      return { content: [text(`Successfully ${res.action} ${res.path} (${res.bytesWritten} bytes).`)] };
    }
    case 'edit_file_remote_ssh': {
      const hasSingle = args.Target !== undefined || args.Replacement !== undefined;
      const hasMulti = args.Edits !== undefined;
      if (hasSingle && hasMulti) throw new Error('Provide either Target/Replacement or Edits, not both.');
      if (!hasSingle && !hasMulti) throw new Error('Provide Target and Replacement, or Edits.');
      if (hasSingle && (args.Target === undefined || args.Replacement === undefined)) {
        throw new Error('Both Target and Replacement are required unless Edits is set.');
      }
      if (hasMulti && (!Array.isArray(args.Edits) || args.Edits.length === 0)) {
        throw new Error('Edits must be a non-empty array.');
      }
      const resolved = posix.resolve(cwd, args.Path);
      const res = await remote.request('edit_file', {
        path: resolved,
        target: args.Target,
        replacement: args.Replacement,
        edits: args.Edits,
      }, 90000, signal);
      return { content: [text(`Edited ${res.path}: applied ${res.editsApplied} edit(s) (${res.replacements} replacement(s)).`)] };
    }
    case 'run_command_remote_ssh': {
      const waitMs = args.WaitMsBeforeAsync;
      const summary = args.toolSummary || args.CommandLine.trim().slice(0, 60);
      const res = await remote.request('run_command', {
        commandLine: args.CommandLine,
        cwd,
        waitMs,
        isDaemon: Boolean(args.IsDaemon),
        toolSummary: summary,
      }, waitMs + 25000, signal);
      if (res.status === 'exited') {
        const body = `Command exited with code ${res.exitCode}.${res.truncated ? ' (Output truncated.)' : ''}\n\nCommand output:\n${res.output}`;
        return { isError: res.exitCode !== 0, content: [text(body)] };
      }
      const body = [
        `Command did not finish within ${waitMs}ms and is running in the background as task ${res.taskId} (${summary}).`,
        `Use manage_task_remote_ssh (target="${args.target}", TaskId="${res.taskId}") to check status, send_input, or kill it.`,
        res.truncated ? 'Output truncated.' : null,
        res.output ? `\nOutput so far:\n${res.output}` : '\n(No output yet.)',
      ].filter(Boolean).join('\n');
      return { isError: false, content: [text(body)] };
    }
    case 'manage_task_remote_ssh': {
      if (args.Action !== 'list' && !args.TaskId) {
        throw new Error('TaskId is required for Action=' + args.Action + '.');
      }
      if (args.Action === 'send_input' && args.Input === undefined) {
        throw new Error('Input is required for Action=send_input.');
      }
      const res = await remote.request('manage_task', {
        action: args.Action,
        taskId: args.TaskId,
        input: args.Input,
      }, 25000, signal);
      if (res.action === 'list') {
        return { content: [text(formatTaskList(res.tasks))] };
      }
      return { content: [text(formatTaskStatus(res))] };
    }
  }
}
