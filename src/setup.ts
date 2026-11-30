import { envSchema } from './schemas/environment.js';

export function settingsFromEnv(env: NodeJS.ProcessEnv) {
  const parsed = envSchema.parse(env);
  const provider = parsed.MERCURY_LLM_PROVIDER;
  const contextWindow = parsed.MERCURY_CONTEXT_WINDOW ?? (provider === 'ollama' ? 16384 : 32768);
  const key = provider === 'deepseek' ? parsed.DEEPSEEK_API_KEY?.trim() : parsed.MERCURY_LLM_API_KEY;
  if (provider === 'deepseek' && !key) throw new Error('Set DEEPSEEK_API_KEY for the DeepSeek provider.');
  if (provider === 'compatible' && !key) throw new Error('Set MERCURY_LLM_API_KEY for the compatible provider.');
  const ollama = new URL(parsed.MERCURY_OLLAMA_URL);
  if (provider === 'ollama' && (ollama.protocol !== 'http:' ||
    !['127.0.0.1', 'localhost', '[::1]'].includes(ollama.hostname) || ollama.username || ollama.password)) {
    throw new Error('Ollama must use a loopback HTTP endpoint.');
  }
  const budget = contextWindow - parsed.MERCURY_OUTPUT_TOKENS - parsed.MERCURY_CONTEXT_MARGIN;
  if (budget < 1024) throw new Error('Invalid model context budget.');
  const defaultModel = { ollama: 'qwen3:8b', deepseek: 'deepseek-flash', compatible: 'gpt-4o-mini' };
  const endpoint = {
    ollama: new URL('api/chat', ollama.href.replace(/\/?$/, '/')).href,
    deepseek: 'https://api.deepseek.com/chat/completions',
    compatible: parsed.MERCURY_LLM_URL,
  };
  return {
    provider, key, contextWindow, budget,
    model: parsed.MERCURY_LLM_MODEL ?? defaultModel[provider],
    endpoint: endpoint[provider],
    outputTokens: parsed.MERCURY_OUTPUT_TOKENS,
    timeoutMs: (parsed.MERCURY_LLM_TIMEOUT ?? (provider === 'compatible' ? 25 : 120)) * 1000,
  };
}

export type Settings = ReturnType<typeof settingsFromEnv>;
