import { readFileSync } from 'node:fs';
import { posix } from 'node:path';
import { initializePythonHelper, launchPythonCommand, parsePythonTarget } from './python-runtime.mjs';

const helperSource = readFileSync(new URL('./remote_helper.py', import.meta.url), 'utf8').replace(/\r\n/g, '\n');
const helperBytes = Buffer.from(helperSource, 'utf8');
const text = value => ({ type: 'text', text: value });

export const gatewayName = 'claude-ssh-mcp';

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
  await initializePythonHelper(remote, {
    helperBytes,
    clientName: gatewayName,
    version,
    signal,
  });
}

export async function call(remote, name, args, cwd, signal) {
  switch (name) {
    case 'SetWorkingDirectory_remote_ssh': {
      const directory = posix.resolve(cwd, args.path);
      const res = await remote.request('set_cwd', { path: directory }, 25000, signal);
      return { isError: false, content: [text(JSON.stringify({ stdout: res.path }))] };
    }
    case 'Read_remote_ssh': {
      const resolved = posix.resolve(cwd, args.path);
      const res = await remote.request('read', {
        path: resolved,
        offset: args.offset,
        limit: args.limit,
      }, 90000, signal);
      if (res.kind === 'image') {
        return { content: [{ type: 'image', data: res.dataBase64, mimeType: res.mimeType }] };
      }
      if (res.kind === 'pdf') {
        return {
          content: [{
            type: 'resource',
            resource: { uri: 'file://' + resolved, mimeType: res.mimeType, blob: res.dataBase64 },
          }],
        };
      }
      return { content: [text(res.text)] };
    }
    case 'Write_remote_ssh': {
      const resolved = posix.resolve(cwd, args.path);
      const res = await remote.request('write', {
        path: resolved,
        content: args.content,
      }, 90000, signal);
      return { content: [text(res.text)] };
    }
    case 'Edit_remote_ssh': {
      const resolved = posix.resolve(cwd, args.path);
      const res = await remote.request('edit', {
        path: resolved,
        old_string: args.old_string,
        new_string: args.new_string,
        replace_all: Boolean(args.replace_all),
      }, 90000, signal);
      return { content: [text(res.text)] };
    }
    case 'Bash_remote_ssh': {
      const timeout = args.timeout ?? 90000;
      const res = await remote.request('bash', {
        command: args.command,
        cwd,
        timeout,
      }, timeout + 15000, signal);
      const parts = [];
      if (res.timedOut) {
        parts.push(`Command timed out after ${timeout}ms.`);
      }
      if (res.stdout) parts.push(res.stdout.replace(/\n$/, ''));
      if (res.stderr) parts.push((parts.length ? 'stderr:\n' : '') + res.stderr.replace(/\n$/, ''));
      if (res.truncated) parts.push('[Output truncated.]');
      if (!parts.length && res.exitCode !== 0) {
        parts.push(`Command exited with code ${res.exitCode}.`);
      }
      const isError = Boolean(res.timedOut || res.exitCode !== 0);
      return {
        isError,
        content: [text(parts.join('\n'))],
        structuredContent: {
          exit_code: res.exitCode,
          timed_out: Boolean(res.timedOut),
        },
      };
    }
  }
}
