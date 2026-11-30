import { z } from 'zod';
import { ScopeError, type Tool, type ToolCall, type ToolResult } from './Tool.js';

export class ToolRegistry {
  constructor(private readonly tools: ReadonlyMap<string, Tool>) {}

  catalog() {
    return Object.fromEntries(
      [...this.tools].filter(([, tool]) => tool.effect !== 'write').map(([name, tool]) => [
        name, { description: tool.description, inputSchema: z.toJSONSchema(tool.schema) },
      ]),
    );
  }

  async run(call: ToolCall, signal: AbortSignal): Promise<ToolResult> {
    signal.throwIfAborted();
    const result = (outcome: ToolResult['outcome'], data: unknown): ToolResult =>
      ({ toolResult: call.tool, outcome, data });
    const tool = this.tools.get(call.tool);
    if (!tool || tool.effect === 'write') return result('unknown_tool', 'Tool is unavailable in plan mode.');
    const parsed = tool.schema.safeParse(call.arguments);
    if (!parsed.success) {
      return result('invalid_arguments', parsed.error.issues.map(({ path, code }) => ({ path, code })));
    }
    try {
      return result('completed', await tool.execute(parsed.data, signal));
    } catch (error) {
      signal.throwIfAborted();
      if (error instanceof ScopeError) return result('scope_denied', error.message);
      return result('execution_error', 'Could not complete the requested repository inspection.');
    }
  }
}
