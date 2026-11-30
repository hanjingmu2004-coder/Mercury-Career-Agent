import { z } from 'zod';

export const toolCallSchema = z.strictObject({
  tool: z.string().min(1),
  arguments: z.record(z.string(), z.unknown()),
});

export type ToolCall = z.infer<typeof toolCallSchema>;
export type ToolResult = {
  toolResult: string;
  outcome: 'completed' | 'unknown_tool' | 'invalid_arguments' | 'scope_denied' | 'execution_error';
  data: unknown;
};

export interface Tool {
  description: string;
  schema: z.ZodType;
  effect: 'read' | 'session' | 'write';
  execute(args: unknown, signal: AbortSignal): Promise<unknown>;
}

export function defineTool<S extends z.ZodType>(
  spec: Omit<Tool, 'schema' | 'execute'> & {
    schema: S;
    execute(args: z.output<S>, signal: AbortSignal): Promise<unknown>;
  },
): Tool {
  return { ...spec, execute: spec.execute as Tool['execute'] };
}

export class ScopeError extends Error {}
