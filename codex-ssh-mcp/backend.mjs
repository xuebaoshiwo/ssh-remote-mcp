import { randomInt, randomUUID } from 'node:crypto';
import { EventEmitter, once } from 'node:events';
import { posix } from 'node:path';
import { StringDecoder } from 'node:string_decoder';

const maxFileBytes = 16 * 1024 * 1024;
const maxOutputBytes = 1024 * 1024;
const maxSessions = 64;
const text = value => ({ type: 'text', text: value });
const writeHint = { readOnlyHint: false, destructiveHint: true, openWorldHint: true };
const yieldTime = { type: 'integer', minimum: 0, description: 'Milliseconds to wait before returning.' };
const outputTokens = { type: 'integer', minimum: 0, description: 'Approximate output token budget. Defaults to 10000.' };
let nextSessionId = randomInt(100000, 1000000000);

export function defineTools(tool, target, path) {
  return [
    tool('exec_command_remote_ssh', 'Remote SSH version of Codex exec_command. Run a shell command on the selected server. Returns output and an exit code, or a session ID if the process is still running. Use it to read and search text files, run tests, and work with Git.', {
      target,
      cmd: { type: 'string', minLength: 1, description: 'Shell command to run on the server.' },
      workdir: { ...path, description: 'Optional working directory override for this command.' },
      shell: { type: 'string', minLength: 1, description: 'POSIX-compatible shell on the server. Defaults to the SSH account’s shell.' },
      login: { type: 'boolean', default: true, description: 'Run the shell with login semantics.' },
      tty: { type: 'boolean', default: false, description: 'Allocate a PTY for interactive commands that need stdin.' },
      yield_time_ms: { ...yieldTime, default: 10000 },
      max_output_tokens: outputTokens,
    }, ['target', 'cmd'], writeHint),
    tool('write_stdin_remote_ssh', 'Remote SSH version of Codex write_stdin. Send input to a running PTY session, or omit chars to poll any running command for new output. Use the session ID and same target returned by exec_command_remote_ssh.', {
      target,
      session_id: { type: 'integer', minimum: 1, description: 'Session ID returned by exec_command_remote_ssh.' },
      chars: { type: 'string', description: 'Characters to send, or an empty string to poll.' },
      yield_time_ms: { ...yieldTime, default: 250 },
      max_output_tokens: outputTokens,
    }, ['target', 'session_id'], writeHint),
    tool('apply_patch_remote_ssh', 'Remote SSH version of Codex apply_patch. Apply an entire Codex patch on the selected server using its native patch engine. Supports adding, updating, moving and deleting files. Relative file paths start at the target’s working directory.', {
      target,
      patch: { type: 'string', minLength: 1, description: 'Complete Codex patch from *** Begin Patch through *** End Patch.' },
    }, ['target', 'patch'], writeHint),
    tool('view_image_remote_ssh', 'Remote SSH version of Codex view_image. Load a PNG, JPEG, GIF or WebP image from the selected server and return it as image content.', {
      target, path,
    }, ['target', 'path'], { readOnlyHint: true, openWorldHint: true }),
  ];
}

function command(remote, argv, cwd, execution, deadline, signal) {
  return remote.request('command/exec', {
    command: argv, cwd, ...execution, sandboxPolicy: { type: 'dangerFullAccess' },
  }, deadline, signal);
}

function receiveOutput(remote, { method, params }) {
  if (method !== 'command/exec/outputDelta') return;
  const session = remote.processes.get(params?.processId);
  const decoder = session?.decoders.get(params?.stream);
  if (!decoder || typeof params.deltaBase64 !== 'string') return;
  session.output.push(decoder.write(Buffer.from(params.deltaBase64, 'base64')));
  session.capReached ||= params.capReached === true;
}

export async function initialize(remote, version, signal) {
  await remote.request('initialize', {
    clientInfo: { name: 'codex-ssh-mcp', title: 'Codex SSH MCP', version }, capabilities: { experimentalApi: true },
  }, 25000, signal);
  remote.send({ method: 'initialized' });
  const account = await remote.request('account/read', { refreshToken: false }, 12000, signal);
  if (account.account !== null) throw new Error('The isolated remote Codex App Server unexpectedly has an account.');
  const probe = await command(remote, ['/bin/bash', '-c', 'printf "%s" "$TMPDIR"'], '/', { timeoutMs: 5000 }, 12000, signal);
  const tempDirectory = probe.stdout.trim();
  const session = posix.dirname(tempDirectory);
  if (probe.exitCode !== 0 || posix.basename(tempDirectory) !== 'tmp' ||
      !/^session-[A-Za-z0-9]{6}$/.test(posix.basename(session)) ||
      posix.dirname(session) !== remote.target.installRoot + '/.codex-ssh-mcp/sessions') {
    throw new Error('Could not verify the remote Codex session directory.');
  }
  remote.tempDirectory = tempDirectory;
  remote.processes = new Map();
  remote.activeProcesses = 0;
  remote.onNotification = message => receiveOutput(remote, message);
}

const enterShell = [
  'set -e',
  'mapfile -d "" -t server_environment < "$1"',
  'export "${server_environment[@]}"',
  'shell=$2',
  'if [[ -z "$shell" ]]; then shell=$SHELL; fi',
  'if [[ -z "$shell" ]]; then shell=/bin/bash; fi',
  'exec "$shell" "$3" "$4"',
].join('\n');

function shellArguments(remote, { cmd, shell, login, tty }, cwd) {
  const script = [
    'unset SSH_CONNECTION SSH_CLIENT SSH_TTY SSH_AUTH_SOCK SSH_AGENT_PID',
    'unset OPENAI_API_KEY CODEX_API_KEY CHATGPT_AUTH_TOKEN',
    'unset ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN CLAUDE_CODE_OAUTH_TOKEN CLAUDE_CODE_SESSION_ACCESS_TOKEN CLAUDE_API_KEY',
    "cd -- '" + cwd.replaceAll("'", "'\\''") + "' || exit",
    cmd,
  ].join('\n');
  const environmentFile = posix.join(posix.dirname(remote.tempDirectory), 'bash.env');
  return ['/usr/bin/env', '-i', ...(tty ? ['TERM=xterm-256color'] : []),
    '/bin/bash', '-c', enterShell, '_', environmentFile, shell ?? '', login === false ? '-c' : '-lc', script];
}

function startProcess(remote, args, cwd) {
  if (remote.processes.size >= maxSessions) {
    const completed = [...remote.processes.values()].find(session => session.result || session.error);
    if (!completed) throw new Error('Too many command sessions on this target. Wait for a running command to finish.');
    remote.processes.delete(completed.processId);
  }
  const id = ++nextSessionId;
  const session = {
    id, processId: 'ssh-mcp-' + id, tty: args.tty === true, events: new EventEmitter(), output: [],
    decoders: new Map([['stdout', new StringDecoder('utf8')], ['stderr', new StringDecoder('utf8')]]),
  };
  remote.processes.set(session.processId, session);
  remote.activeProcesses++;
  const finish = (result, error) => {
    for (const decoder of session.decoders.values()) session.output.push(decoder.end());
    session.result = result;
    session.error = error;
    remote.activeProcesses--;
    session.events.emit('complete');
    remote.onActivityChange?.();
  };
  void command(remote, shellArguments(remote, args, cwd), cwd, {
    processId: session.processId, tty: session.tty, streamStdin: session.tty, streamStdoutStderr: true,
    outputBytesCap: maxOutputBytes, disableTimeout: true,
  }).then(result => finish(result, null), error => finish(null, error));
  return session;
}

function truncateOutput(output, maxTokens) {
  const budget = 4 * Math.min(maxTokens ?? 10000, maxOutputBytes);
  if (output.length <= budget) return { output, truncated: false };
  const points = Array.from(output);
  if (points.length <= budget) return { output, truncated: false };
  const half = Math.floor(budget / 2);
  const head = points.slice(0, half).join('');
  const tail = half ? points.slice(-half).join('') : '';
  return { output: head + '\n… output truncated …\n' + tail, truncated: true };
}

async function collect(remote, session, args, defaultYield, startedAt, signal) {
  const milliseconds = Math.min(30000, Math.max(1, args.yield_time_ms ?? defaultYield));
  if (!session.result && !session.error) {
    try {
      await once(session.events, 'complete', { signal: AbortSignal.any([signal, AbortSignal.timeout(milliseconds)]) });
    } catch (error) {
      signal.throwIfAborted();
      if (error.name !== 'AbortError') throw error;
    }
  }
  signal.throwIfAborted();
  const received = session.output.join('') + (session.result?.stdout ?? '') + (session.result?.stderr ?? '');
  session.output.length = 0;
  const { output, truncated } = truncateOutput(received, args.max_output_tokens);
  const elapsed = (performance.now() - startedAt) / 1000;
  const info = { wall_time_s: elapsed, output };
  let status = 'Process running with session ID ' + session.id;
  if (session.result || session.error) {
    remote.processes.delete(session.processId);
    if (session.error) throw session.error;
    info.exit_code = session.result.exitCode;
    status = 'Process exited with code ' + info.exit_code;
  } else {
    info.session_id = session.id;
  }
  if (truncated || session.capReached) info.output_truncated = true;
  session.capReached = false;
  return {
    isError: Boolean(info.exit_code),
    content: [text('Wall time: ' + elapsed.toFixed(3) + ' seconds\n' + status +
      (info.output_truncated ? '\nOutput truncated.' : '') + '\nOutput:\n' + output)],
    structuredContent: info,
  };
}

async function execCommand(remote, args, cwd, signal) {
  const startedAt = performance.now();
  signal.throwIfAborted();
  const session = startProcess(remote, args, posix.resolve(cwd, args.workdir ?? '.'));
  try {
    return await collect(remote, session, args, 10000, startedAt, signal);
  } catch (error) {
    if (signal.aborted && !session.result && !session.error) {
      try {
        await remote.request('command/exec/terminate', { processId: session.processId }, 5000);
      } catch {
        if (!session.result && !session.error) remote.close();
      }
    }
    throw error;
  }
}

async function writeStdin(remote, args, signal) {
  const startedAt = performance.now();
  const session = remote.processes.get('ssh-mcp-' + args.session_id);
  if (!session) throw new Error('Unknown command session ID for this target and connection.');
  if (args.chars && !session.result && !session.error) {
    if (!session.tty) throw new Error('This command has no interactive stdin. Use tty=true when starting an interactive command.');
    try {
      await remote.request('command/exec/write', {
        processId: session.processId, deltaBase64: Buffer.from(args.chars).toString('base64'),
      }, 12000, signal);
    } catch (error) {
      if (!session.result && !session.error) throw error;
    }
  }
  return collect(remote, session, args, 250, startedAt, signal);
}

async function applyPatch(remote, patch, cwd, signal) {
  const bytes = Buffer.from(patch);
  if (bytes.length > maxFileBytes) throw new Error('Patch exceeds 16 MiB.');
  const input = posix.join(remote.tempDirectory, 'patch-' + randomUUID());
  try {
    await remote.request('fs/writeFile', { path: input, dataBase64: bytes.toString('base64') }, 90000, signal);
    // The executable's apply_patch argv[0] reads stdin, avoiding Linux's per-argument size limit.
    const result = await command(remote, [
      '/bin/bash', '-c', 'exec -a apply_patch "$1" < "$2"', '_', remote.target.binary, input,
    ], cwd, { timeoutMs: 90000 }, 105000, signal);
    return {
      isError: result.exitCode !== 0,
      content: [text((result.stdout ?? '') + (result.stderr ?? ''))],
      structuredContent: { exit_code: result.exitCode },
    };
  } finally {
    if (!signal.aborted && !remote.closed) {
      await remote.request('fs/remove', { path: input, force: true }, 5000, signal).catch(() => {});
    }
  }
}

function imageMimeType(data) {
  if (data.subarray(0, 8).equals(Buffer.from('89504e470d0a1a0a', 'hex'))) return 'image/png';
  if (data.subarray(0, 3).equals(Buffer.from('ffd8ff', 'hex'))) return 'image/jpeg';
  if (['GIF87a', 'GIF89a'].includes(data.toString('ascii', 0, 6))) return 'image/gif';
  if (data.toString('ascii', 0, 4) === 'RIFF' && data.toString('ascii', 8, 12) === 'WEBP') return 'image/webp';
  throw new Error('The remote file is not a supported PNG, JPEG, GIF or WebP image.');
}

async function viewImage(remote, file, signal) {
  const metadata = await remote.request('fs/getMetadata', { path: file }, 12000, signal);
  if (!metadata?.isFile) throw new Error('The image path must point to a regular file.');
  const { dataBase64 } = await remote.request('fs/readFile', { path: file }, 90000, signal);
  if (typeof dataBase64 !== 'string') throw new Error('Invalid Codex file response.');
  if (dataBase64.length > Math.ceil(maxFileBytes / 3) * 4) throw new Error('Image exceeds 16 MiB.');
  const data = Buffer.from(dataBase64, 'base64');
  if (data.length > maxFileBytes) throw new Error('Image exceeds 16 MiB.');
  return { content: [{ type: 'image', data: dataBase64, mimeType: imageMimeType(data) }] };
}

export async function call(remote, name, args, cwd, signal) {
  switch (name) {
    case 'exec_command_remote_ssh':
      return execCommand(remote, args, cwd, signal);
    case 'write_stdin_remote_ssh':
      return writeStdin(remote, args, signal);
    case 'apply_patch_remote_ssh':
      return applyPatch(remote, args.patch, cwd, signal);
    case 'view_image_remote_ssh':
      return viewImage(remote, posix.resolve(cwd, args.path), signal);
    case 'SetWorkingDirectory_remote_ssh': {
      const directory = posix.resolve(cwd, args.path);
      const result = await command(remote, ['/bin/bash', '-c', 'pwd -P'], directory, { timeoutMs: 10000 }, 25000, signal);
      return { isError: result.exitCode !== 0, content: [text(JSON.stringify(result))] };
    }
  }
}
