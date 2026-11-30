import { execFile } from 'node:child_process';
import { realpath } from 'node:fs/promises';
import { promisify } from 'node:util';

export async function resolveWorkspace(path: string) {
  const root = await realpath(path);
  const { stdout } = await promisify(execFile)('git', ['rev-parse', '--is-inside-work-tree'],
    { cwd: root, timeout: 10_000 });
  if (stdout.trim() !== 'true') throw new Error('Mercury requires a local Git worktree.');
  return root;
}
