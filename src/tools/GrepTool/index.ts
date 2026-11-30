import { z } from 'zod';
import { defineTool } from '../../Tool.js';
import { grepFiles } from '../../utils/git/index.js';

export function createGrepTool(root: string) {
  return defineTool({
    description: 'Search literal text in tracked and non-ignored files; return paths and line numbers.',
    effect: 'read',
    schema: z.strictObject({
      query: z.string().min(1).max(250).regex(/^[^\r\n\0]+$/),
      pattern: z.string().min(1).max(250).optional(),
      offset: z.number().int().min(0).default(0),
      limit: z.number().int().min(1).max(30).default(15),
    }),
    async execute(args, signal) {
      const matches = await grepFiles(root, signal, args.query, args.pattern);
      const end = args.offset + args.limit;
      return { matches: matches.slice(args.offset, end), nextOffset: end < matches.length ? end : null };
    },
  });
}
