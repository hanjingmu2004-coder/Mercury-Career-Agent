import { open } from 'node:fs/promises';
import { z } from 'zod';
import { defineTool } from '../../Tool.js';
import { workspaceFile } from '../../utils/path.js';

const limit = 128 * 1024;

export function createFileReadTool(root: string) {
  return defineTool({
    description: 'Read UTF-8 source by one-based line number.',
    schema: z.strictObject({
      path: z.string().min(1),
      start: z.number().int().positive().default(1),
      count: z.number().int().min(1).max(200).default(40),
    }),
    effect: 'read',
    async execute(args, signal) {
      const path = await workspaceFile(root, args.path);
      signal.throwIfAborted();
      const file = await open(path, 'r');
      try {
        const stat = await file.stat();
        if (!stat.isFile() || stat.size > limit) throw new Error('Unsupported text file.');
        const buffer = Buffer.alloc(limit + 1);
        let size = 0;
        while (size < buffer.length) {
          signal.throwIfAborted();
          const { bytesRead } = await file.read(buffer, size, buffer.length - size);
          if (!bytesRead) break;
          size += bytesRead;
        }
        const bytes = buffer.subarray(0, size);
        if (size > limit || bytes.includes(0)) throw new Error('Unsupported text file.');
        const text = new TextDecoder('utf-8', { fatal: true }).decode(bytes);
        const lines = text ? text.split(/\r?\n/) : [];
        if (text.endsWith('\n')) lines.pop();
        const page = [];
        let sizeInContext = 0;
        for (const [index, line] of lines.slice(args.start - 1, args.start - 1 + args.count).entries()) {
          const snippet = Array.from(line).slice(0, 250).join('');
          sizeInContext += Buffer.byteLength(JSON.stringify(snippet)) + 2;
          if (sizeInContext > 3200) break;
          page.push({ line: args.start + index, text: snippet, truncated: snippet !== line });
        }
        const next = args.start + page.length;
        return { path: args.path, lines: page, nextStart: next <= lines.length ? next : null };
      } finally {
        await file.close();
      }
    },
  });
}
