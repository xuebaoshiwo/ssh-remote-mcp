const bootstrapPython = [
  'import os, sys',
  'n = int(sys.argv[1])',
  'buf = bytearray()',
  'while len(buf) < n:',
  '    chunk = os.read(0, n - len(buf))',
  '    if not chunk:',
  '        raise SystemExit(1)',
  '    buf.extend(chunk)',
  'p = os.path.join(os.environ["SSH_MCP_SESSION_DIR"], "remote_helper.py")',
  'with open(p, "wb") as f:',
  '    f.write(buf)',
  'exec(compile(bytes(buf), p, "exec"), {"__name__": "__main__", "__file__": p})',
].join('\n');

export function parsePythonTarget(entry, name, linuxPath) {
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

export function launchPythonCommand(target, { gatewayName, helperBytes, quote, captureServerShell, extraEnv = [] }) {
  const sharedEnvironment = [
    'HOME="$session/home"',
    'XDG_CONFIG_HOME="$session/config"',
    'XDG_CACHE_HOME="$session/cache"',
    'XDG_DATA_HOME="$session/data"',
    'TMPDIR="$session/tmp"',
    'PATH=/usr/local/bin:/usr/bin:/bin',
    'SHELL=/bin/bash',
    'LANG=C.UTF-8',
    'PYTHONUTF8=1',
    'SSH_MCP_BASH_ENV="$session/bash.env"',
    'SSH_MCP_SESSION_DIR="$session"',
    ...extraEnv,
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
        'if ! test -x "$python_bin"; then echo "SSH_MCP_NO_PYTHON3: $python_bin" >&2; exit 127; fi',
      ]
    : [
        'python_bin=$(PATH=/usr/local/bin:/usr/bin:/bin command -v python3 || true)',
        'if [ -z "$python_bin" ]; then echo "SSH_MCP_NO_PYTHON3" >&2; exit 127; fi',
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

export async function initializePythonHelper(remote, { helperBytes, clientName, version, signal }) {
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
    clientInfo: { name: clientName, version },
  }, 25000, signal);
  if (!init?.ok) throw new Error('Could not initialize the remote Python helper (' + clientName + ').');
  return init;
}
