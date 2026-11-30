import type { Message } from './services/model.js';

function cost(messages: readonly Message[]): number {
  return messages.reduce((total, item) => total + Buffer.byteLength(item.content) + 16, 8);
}

export function projectContext(system: Message, history: readonly Message[][], turn: readonly Message[], limit: number) {
  const required = [system, ...turn];
  let remaining = limit - cost(required);
  if (remaining < 0) {
    throw new Error('The current task exceeds the model input budget. Narrow the task or increase the window.');
  }
  const recent: Message[] = [];
  for (const previous of [...history].reverse()) {
    const size = cost(previous);
    if (size > remaining) break;
    recent.unshift(...previous);
    remaining -= size;
  }
  return [system, ...recent, ...turn];
}
