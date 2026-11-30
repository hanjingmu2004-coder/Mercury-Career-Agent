import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { win32 } from 'node:path';
import { ScopeError } from '../../Tool.js';

const execute = promisify(execFile);

export function gitGlob(pattern: string) {
  if (win32.isAbsolute(pattern) || pattern.includes(':') || pattern.includes('\\') ||
    pattern.split('/').some(part => part === '..' || part.toLowerCase() === '.git')) {
    throw new ScopeError('Glob must be relative to the workspace.');
  }
  return ':(glob)' + pattern;
}

export async function trackedFiles(root: string, signal: AbortSignal, pattern?: string) {
  const { stdout } = await execute(
    'git', ['-c', 'core.fsmonitor=false', 'ls-files', '-z', '--cached', '--others', '--exclude-standard',
      ...(pattern ? ['--', gitGlob(pattern)] : [])],
    { cwd: root, signal, timeout: 10_000, maxBuffer: 4 * 1024 * 1024 },
  );
  return [...new Set(stdout.split('\0').filter(Boolean))].sort();
}

export async function grepFiles(root: string, signal: AbortSignal, query: string, pattern?: string) {
  try {
    const { stdout } = await execute(
      'git', ['-c', 'core.fsmonitor=false', 'grep', '--untracked', '-z', '-n', '-I', '-F', '-e', query,
        '--', ...(pattern ? [gitGlob(pattern)] : [])],
      { cwd: root, signal, timeout: 10_000, maxBuffer: 4 * 1024 * 1024 },
    );
    return [...stdout.matchAll(/([^\0]+)\0(\d+)\0([^\n]*)\n/g)].map(match => ({
      path: match[1], line: Number(match[2]), text: match[3].replace(/\r$/, '').slice(0, 250),
    }));
  } catch (error) {
    if ((error as { code?: number | string }).code === 1 && !signal.aborted) return [];
    throw error;
  }
}
