import { z } from 'zod';
import { defineTool } from '../../Tool.js';
import { taskStatus, type Tasks } from '../../tasks.js';

export function createTaskUpdateTool(tasks: Tasks) {
  return defineTool({
    description: 'Update or delete a session checklist item.',
    effect: 'session',
    schema: z.strictObject({ id: z.string().regex(/^\d+$/), status: taskStatus }),
    async execute(args) { return tasks.update(args.id, args.status); },
  });
}
