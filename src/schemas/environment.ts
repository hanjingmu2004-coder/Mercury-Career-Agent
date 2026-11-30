import { z } from 'zod';

export const envSchema = z.object({
  MERCURY_LLM_PROVIDER: z.enum(['ollama', 'compatible', 'deepseek']).default('deepseek'),
  DEEPSEEK_API_KEY: z.string().optional(),
  MERCURY_LLM_API_KEY: z.string().optional(),
  MERCURY_LLM_URL: z.url().default('https://api.openai.com/v1/chat/completions'),
  MERCURY_OLLAMA_URL: z.url().default('http://127.0.0.1:11434'),
  MERCURY_LLM_MODEL: z.string().min(1).optional(),
  MERCURY_CONTEXT_WINDOW: z.coerce.number().int().min(2048).optional(),
  MERCURY_OUTPUT_TOKENS: z.coerce.number().int().positive().default(3500),
  MERCURY_CONTEXT_MARGIN: z.coerce.number().int().min(0).default(1024),
  MERCURY_LLM_TIMEOUT: z.coerce.number().positive().optional(),
});
