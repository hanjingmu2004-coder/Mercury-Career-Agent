# Database and model providers

Mercury uses actual on-disk SQLite for accounts, plans, resumes, tool receipts and audit state, SQLite FTS5 for lexical memory retrieval, and Mem0 OSS with embedded persistent Qdrant for semantic memory. No Docker or database service installation is needed for this single-process Windows development setup. PostgreSQL plus server-mode Qdrant is the proposed production migration for concurrent deployment; PostgreSQL is not currently implemented. Preserve the existing data directory and use private backups.

## Local model API (default development configuration)

The environment-driven configuration defaults to Ollama when no cloud key is set. The installed qwen3:8b model is used for chat, planning assistance, resume and guide generation, with native HTTP POST /api/chat. Memory embeddings remain bge-m3. No API key or external transmission is needed for the default loopback provider.

```powershell
$env:MERCURY_LLM_PROVIDER = 'ollama'
$env:MERCURY_LLM_MODEL = 'qwen3:8b'
$env:MERCURY_OLLAMA_URL = 'http://127.0.0.1:11434'
npm run dev
```

Use the installed Ollama service. The configured local context window defaults to 16384, and the request timeout to 120 seconds. Adjust these based on available RAM/VRAM. Model mode does not permit automatic external actions; all model-backed generation still follows existing tool approval.

## Cloud API (optional)

Set an OpenAI Chat Completions-compatible endpoint and model supported by your provider. Explicitly opting in sends relevant career data to that provider for generation. Use the provider's own key, never commit or send it in chat.

```powershell
$env:MERCURY_LLM_PROVIDER = 'compatible'
$env:MERCURY_LLM_URL = 'https://api.openai.com/v1/chat/completions'
$env:MERCURY_LLM_MODEL = 'gpt-4o-mini'
$env:MERCURY_LLM_API_KEY = Read-Host 'Provider API key' -MaskInput
npm run dev
```

The external endpoint is not contacted without a configured key. To use deterministic local templates instead, set MERCURY_LLM_PROVIDER=template. Restart the app after changing settings. GET /api/health reports configuration, not an actual provider inference health check.

Configured-model conversation is model-first: normal messages do not trigger deterministic keyword proposals, and no fixed response is substituted if inference fails. The explicit `Plan:` command remains a separate deterministic workflow entry. Every successful model reply carries the provider, configured model name, and measured inference duration; the UI distinguishes configured status from a successful reply.
