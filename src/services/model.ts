import { z } from 'zod';
import type { UsageTracker } from '../cost-tracker.js';
import type { Settings } from '../setup.js';

export type Message = { role: 'system' | 'user' | 'assistant'; content: string };
export interface Model {
  complete(messages: readonly Message[], signal: AbortSignal): Promise<string>;
}

const messageSchema = z.object({ content: z.string().trim().min(1) });
const localSchema = z.object({ message: messageSchema, done_reason: z.string().optional() });
const remoteSchema = z.object({
  choices: z.array(z.object({ message: messageSchema, finish_reason: z.string().nullable().optional() })).min(1),
});

const count = z.number().int().nonnegative();
const ollamaUsage = z.object({ prompt_eval_count: count, eval_count: count });
const compatibleUsage = z.object({ usage: z.object({ prompt_tokens: count, completion_tokens: count }) });

export function createModel(settings: Settings, tracker?: UsageTracker): Model {
  return {
    async complete(messages, signal) {
      signal.throwIfAborted();
      const local = settings.provider === 'ollama';
      const controller = new AbortController();
      const cancel = () => controller.abort(signal.reason);
      signal.addEventListener('abort', cancel, { once: true });
      const timer = setTimeout(() => controller.abort(), settings.timeoutMs);
      try {
        const response = await fetch(settings.endpoint, {
          method: 'POST',
          redirect: 'error',
          signal: controller.signal,
          headers: {
            'Content-Type': 'application/json',
            ...(local ? {} : { Authorization: 'Bearer ' + settings.key }),
          },
          body: JSON.stringify({
            model: settings.model, messages, stream: false,
            ...(local ? { think: false, options: { num_ctx: settings.contextWindow, num_predict: settings.outputTokens } }
              : { max_tokens: settings.outputTokens }),
          }),
        });
        if (!response.ok) throw new Error('Provider request failed.');
        const data: unknown = await response.json();
        if (local) {
          const usage = ollamaUsage.safeParse(data);
          tracker?.record(usage.success ? { input: usage.data.prompt_eval_count, output: usage.data.eval_count } : undefined);
        } else {
          const usage = compatibleUsage.safeParse(data);
          tracker?.record(usage.success ? { input: usage.data.usage.prompt_tokens, output: usage.data.usage.completion_tokens } : undefined);
        }
        const reply = local ? localSchema.parse(data) : remoteSchema.parse(data).choices[0];
        const reason = 'done_reason' in reply ? reply.done_reason :
          'finish_reason' in reply ? reply.finish_reason : undefined;
        if (reason === 'length' || reason === 'content_filter' || reply.message.content.length > 30000) {
          throw new Error('Model reply was incomplete.');
        }
        return reply.message.content;
      } catch (error) {
        signal.throwIfAborted();
        if (controller.signal.aborted) throw new Error('Model request timed out.');
        throw new Error('Model request failed or returned incomplete output.', { cause: error });
      } finally {
        clearTimeout(timer);
        signal.removeEventListener('abort', cancel);
      }
    },
  };
}
