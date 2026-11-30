import { z } from 'zod';
import { defineTool } from '../../Tool.js';
import { trackedFiles } from '../../utils/git/index.js';

export function createGlobTool(root: string) {
  return defineTool({
    description: 'Find tracked and non-ignored files by a Git glob pattern.',
    effect: 'read',
    schema: z.strictObject({
      pattern: z.string().min(1).max(250),
      offset: z.number().int().min(0).default(0),
      limit: z.number().int().min(1).max(100).default(40),
    }),
    async execute(args, signal) {
      const names = await trackedFiles(root, signal, args.pattern);
      const end = args.offset + args.limit;
      return { paths: names.slice(args.offset, end), nextOffset: end < names.length ? end : null };
    },
  });
}
