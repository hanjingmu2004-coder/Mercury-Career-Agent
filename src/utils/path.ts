import { lstat, realpath } from 'node:fs/promises';
import { isAbsolute, relative, resolve, sep, win32 } from 'node:path';
import { ScopeError } from '../Tool.js';

export async function workspaceFile(root: string, name: string): Promise<string> {
  const parts = name.split(/[\\/]/);
  if (isAbsolute(name) || win32.isAbsolute(name) || name.includes(':') ||
    parts.some(part => !part || part === '.' || part === '..' || /[ .]$/.test(part) || part.toLowerCase() === '.git')) {
    throw new ScopeError('Expected a file path inside the workspace.');
  }
  let path = root;
  for (const [index, part] of parts.entries()) {
    path = resolve(path, part);
    const entry = await lstat(path);
    if (entry.isSymbolicLink()) throw new ScopeError('Symbolic links and junctions are outside tool scope.');
    if (index === parts.length - 1 && !entry.isFile()) throw new ScopeError('Expected a regular file.');
  }
  const physical = relative(root, await realpath(path));
  if (!physical || isAbsolute(physical) || physical === '..' || physical.startsWith('..' + sep)) {
    throw new ScopeError('File resolves outside the workspace.');
  }
  return path;
}
