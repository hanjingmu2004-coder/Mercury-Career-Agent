import { z } from 'zod';
import { defineTool } from '../../Tool.js';
import { type Tasks } from '../../tasks.js';

export function createTaskGetTool(tasks: Tasks) {
  return defineTool({
    description: 'Read one session checklist item.',
    effect: 'session',
    schema: z.strictObject({ id: z.string().regex(/^\d+$/) }),
    async execute(args) { return tasks.get(args.id); },
  });
}
