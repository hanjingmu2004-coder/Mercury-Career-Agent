import { randomUUID } from 'node:crypto';
import { mkdir, open, readFile, rename, unlink, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { z } from 'zod';
import type { Message } from './services/model.js';

const idSchema = z.uuid();
const sessionSchema = z.strictObject({
  workspace: z.string(),
  revision: z.number().int().positive(),
  turns: z.array(z.array(z.strictObject({
    role: z.enum(['system', 'user', 'assistant']),
    content: z.string(),
  }))).max(20),
});

export class TurnHistory {
  private readonly history: Message[][];
  private revision: number;

  constructor(turns: Message[][] = [], private readonly path?: string,
    private readonly workspace?: string, readonly id?: string, revision = 0) {
    this.history = turns;
    this.revision = revision;
  }

  get turns(): readonly Message[][] { return this.history; }

  static async open(directory: string, workspace: string, id?: string) {
    await mkdir(directory, { recursive: true, mode: 0o700 });
    const sessionId = id === undefined ? randomUUID() : idSchema.parse(id);
    const path = join(directory, sessionId + '.json');
    if (!id) return new TurnHistory([], path, workspace, sessionId);
    const saved = sessionSchema.parse(JSON.parse(await readFile(path, 'utf8')));
    if (saved.workspace !== workspace) throw new Error('Session belongs to another workspace.');
    return new TurnHistory(saved.turns, path, workspace, sessionId, saved.revision);
  }

  async append(turn: Message[]) {
    const turns = [...this.history, turn].slice(-20);
    if (this.path) {
      const lockPath = this.path + '.lock';
      const temporary = this.path + '.' + randomUUID() + '.tmp';
      const lock = await open(lockPath, 'wx', 0o600);
      try {
        const previous = this.revision;
        if (previous) {
          const saved = sessionSchema.parse(JSON.parse(await readFile(this.path, 'utf8')));
          if (saved.revision !== previous || saved.workspace !== this.workspace) {
            throw new Error('Session changed elsewhere. Resume the latest saved state.');
          }
        }
        await writeFile(temporary, JSON.stringify({
          workspace: this.workspace, revision: previous + 1, turns,
        }), { flag: 'wx', mode: 0o600 });
        await rename(temporary, this.path);
        this.revision++;
      } finally {
        await lock.close();
        await unlink(lockPath);
        await unlink(temporary).catch((error: NodeJS.ErrnoException) => {
          if (error.code !== 'ENOENT') throw error;
        });
      }
    }
    this.history.splice(0, this.history.length, ...turns);
  }
}
