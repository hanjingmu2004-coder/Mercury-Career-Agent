import { z } from 'zod';
import { defineTool } from '../../Tool.js';
import { type Tasks } from '../../tasks.js';

export function createTaskCreateTool(tasks: Tasks) {
  return defineTool({
    description: 'Create a session checklist item.',
    effect: 'session',
    schema: z.strictObject({ subject: z.string().min(1).max(120), description: z.string().max(500).default('') }),
    async execute(args) { return tasks.create(args.subject, args.description); },
  });
}
