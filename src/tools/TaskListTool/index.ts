import { z } from 'zod';
import { defineTool } from '../../Tool.js';
import { type Tasks } from '../../tasks.js';

export function createTaskListTool(tasks: Tasks) {
  return defineTool({
    description: 'List the current session checklist.',
    effect: 'session',
    schema: z.strictObject({  }),
    async execute() { return tasks.list(); },
  });
}
