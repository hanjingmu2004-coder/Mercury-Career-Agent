import type { QueryEngine } from './QueryEngine.js';
import type { UsageTracker } from './cost-tracker.js';

export const commands = ['/help', '/act', '/history', '/usage', '/quit'] as const;

export function runCommand(input: string, engine: QueryEngine, usage: UsageTracker):
  { text: string } | { exit: true } | { act: true } | undefined {
  if (!input.startsWith('/')) return undefined;
  if (input === '/quit') return { exit: true };
  if (input === '/act') return { act: true };
  if (input === '/help') {
    return { text: commands.join('  ') + '\n/act opens a new coding session in this workspace. Esc cancels the current task.' };
  }
  if (input === '/history') {
    const state = engine.historyStatus();
    return { text: 'Session: ' + (state.id ?? 'in-memory') + ' · Completed turns: ' + state.turns };
  }
  if (input === '/usage') {
    const state = usage.report();
    return { text: 'Provider-reported tokens: ' + state.inputTokens + ' input, ' + state.outputTokens +
      ' output · Requests reporting usage: ' + state.measuredRequests +
      ' · Unreported: ' + state.unreportedRequests };
  }
  return { text: 'Unknown command. Use /help.' };
}
