# Live web research, separate from personal memory

Mercury now defaults to OpenAI Responses API's hosted `web_search` tool for public, time-sensitive knowledge. No local general-purpose web corpus or document embedding pipeline is required. The existing SQLite + Mem0/Qdrant personal memory, reflection experience, and evidence checkpoints are unchanged. Saved opportunities and the authorized job-provider adapter remain useful for structured applications.

Public question → Chat model proposes a web.search call → user reviews the exact query → ToolHub validates and invokes OpenAI → cited answer and source receipt → Chat/Console display clickable citations.

Only the current approved query is sent to the search provider, not the private profile or recalled memories. Results are flagged untrusted and not automatically replayed into the model context or promoted to durable facts. Searches do not submit applications or modify employer sites.

## Setup on Windows

```powershell
cd D:\005_programs\Mercury-Career-Agent
$env:MERCURY_WEB_SEARCH_PROVIDER = 'openai'
$env:MERCURY_OPENAI_WEB_MODEL = 'gpt-5-mini'
$env:MERCURY_OPENAI_WEB_KEY = Read-Host 'OpenAI API key' -MaskInput
npm run dev
```

Use a dedicated app key (MERCURY_OPENAI_WEB_KEY) rather than implicitly reusing an unrelated host credential. API access and billing depend on the OpenAI API account; the ChatGPT web subscription does not automatically configure this application's API key. The public endpoint is https://api.openai.com/v1/responses. The backend sends a required web_search tool and validates that a completed search call and usable citations occurred; it does not substitute fabricated results on failure. The legacy Brave adapter is available only by setting MERCURY_WEB_SEARCH_PROVIDER=brave and its separate key.

Test by asking for current public vacancies in Chat or using Console → Tools & Permissions → Internet research. Confirm the exact query before sending it. The returned citations link directly to sources. API errors and unavailable credentials are surfaced explicitly.

Official documentation: https://developers.openai.com/api/docs/guides/tools-web-search
