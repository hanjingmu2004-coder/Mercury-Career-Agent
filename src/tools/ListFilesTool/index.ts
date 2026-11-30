import { z } from 'zod';
import { defineTool } from '../../Tool.js';
import { trackedFiles } from '../../utils/git/index.js';

export function createListFilesTool(root: string) {
  return defineTool({
    description: 'List tracked and non-ignored Git files, in stable pages.',
    schema: z.strictObject({
      offset: z.number().int().min(0).default(0),
      limit: z.number().int().min(1).max(100).default(40),
    }),
    effect: 'read',
    async execute(args, signal) {
      const names = await trackedFiles(root, signal);
      const end = args.offset + args.limit;
      return { paths: names.slice(args.offset, end), nextOffset: end < names.length ? end : null };
    },
  });
}
