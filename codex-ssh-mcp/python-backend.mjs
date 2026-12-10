import { readFileSync } from 'node:fs';
import { posix } from 'node:path';
import { initializePythonHelper, launchPythonCommand, parsePythonTarget } from '../claude-ssh-mcp/python-runtime.mjs';

const helperSource = readFileSync(new URL('./remote_helper.py', import.meta.url), 'utf8').replace(/\r\n/g, '\n');
const helperBytes = Buffer.from(helperSource, 'utf8');
const maxFileBytes = 16 * 1024 * 1024;
const maxOutputBytes = 1024 * 1024;
const text = value => ({ type: 'text', text: value });

export const gatewayName = 'codex-ssh-mcp';

export function parseTarget(entry, name, linuxPath) {
  return parsePythonTarget(entry, name, linuxPath);
}

export function launchCommand(target, quote, captureServerShell) {
  return launchPythonCommand(target, {
    gatewayName,
    helperBytes,
    quote,
    captureServerShell,
  });
}

export async function initialize(remote, version, signal) {
  remote.activeProcesses = 0;
  remote.onNotification = message => {
    if (message?.method === 'codex/activeProcesses' && typeof message.params?.count === 'number') {
      remote.activeProcesses = Math.max(0, message.params.count);
      remote.onActivityChange?.();
    }
  };
  await initializePythonHelper(remote, {
    helperBytes,
    clientName: gatewayName,
    version,
    signal,
  });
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

function formatCommandResponse(res, maxOutputTokens, startedAt) {
  const { output, truncated } = truncateOutput(res.output ?? '', maxOutputTokens);
  const elapsed = (performance.now() - startedAt) / 1000;
  const info = { wall_time_s: elapsed, output };
  let status;
  if (res.status === 'exited') {
    info.exit_code = res.exitCode;
    status = 'Process exited with code ' + info.exit_code;
  } else {
    info.session_id = res.sessionId;
    status = 'Process running with session ID ' + res.sessionId;
  }
  if (truncated || res.capReached) info.output_truncated = true;
  return {
    isError: Boolean(info.exit_code),
    content: [text('Wall time: ' + elapsed.toFixed(3) + ' seconds\n' + status +
      (info.output_truncated ? '\nOutput truncated.' : '') + '\nOutput:\n' + output)],
    structuredContent: info,
  };
}

export async function call(remote, name, args, cwd, signal) {
  switch (name) {
    case 'SetWorkingDirectory_remote_ssh': {
      const directory = posix.resolve(cwd, args.path);
      const res = await remote.request('set_cwd', { path: directory }, 25000, signal);
      return { isError: false, content: [text(JSON.stringify({ stdout: res.path }))] };
    }
    case 'exec_command_remote_ssh': {
      const startedAt = performance.now();
      const yieldMs = Math.min(30000, Math.max(1, args.yield_time_ms ?? 10000));
      const directory = posix.resolve(cwd, args.workdir ?? '.');
      const res = await remote.request('exec_command', {
        cmd: args.cmd,
        cwd: directory,
        shell: args.shell,
        login: args.login !== false,
        tty: args.tty === true,
        yieldMs,
      }, yieldMs + 25000, signal);
      return formatCommandResponse(res, args.max_output_tokens, startedAt);
    }
    case 'write_stdin_remote_ssh': {
      const startedAt = performance.now();
      const yieldMs = Math.min(30000, Math.max(1, args.yield_time_ms ?? 250));
      const res = await remote.request('write_stdin', {
        sessionId: args.session_id,
        chars: args.chars ?? '',
        yieldMs,
      }, yieldMs + 25000, signal);
      return formatCommandResponse(res, args.max_output_tokens, startedAt);
    }
    case 'apply_patch_remote_ssh': {
      if (Buffer.byteLength(args.patch, 'utf8') > maxFileBytes) {
        throw new Error('Patch exceeds 16 MiB.');
      }
      const res = await remote.request('apply_patch', {
        patch: args.patch,
        cwd,
      }, 90000, signal);
      return {
        isError: res.exitCode !== 0,
        content: [text(res.output ?? '')],
        structuredContent: { exit_code: res.exitCode },
      };
    }
    case 'view_image_remote_ssh': {
      const resolved = posix.resolve(cwd, args.path);
      const res = await remote.request('view_image', { path: resolved }, 90000, signal);
      return { content: [{ type: 'image', data: res.dataBase64, mimeType: res.mimeType }] };
    }
  }
}
