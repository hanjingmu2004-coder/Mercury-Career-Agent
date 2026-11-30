import assert from 'node:assert/strict';
import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { QueryEngine, type QueryEvent } from '../QueryEngine.js';
import { ToolRegistry } from '../tools.js';
import { createFileReadTool } from '../tools/FileReadTool/index.js';
import { settingsFromEnv } from '../setup.js';

test('query passes validated UTF-8 file evidence back to the model', async t => {
  const root = await mkdtemp(join(tmpdir(), 'mercury-ts-'));
  t.after(() => rm(root, { recursive: true, force: true }));
  await writeFile(join(root, 'app.py'), 'first\r\nsecond\r\n');
  const tools = new ToolRegistry(new Map([['read_file', createFileReadTool(root)]]));
  const signal = new AbortController().signal;
  const engine = new QueryEngine({
    async complete(messages) {
      const last = messages.at(-1)?.content;
      if (last === 'Read the second line') {
        return JSON.stringify({ tool: 'read_file', arguments: { path: 'app.py', start: 2 } });
      }
      const receipt = JSON.parse(last!);
      assert.deepEqual(receipt.data.lines, [{ line: 2, text: 'second', truncated: false }]);
      return 'app.py:2 contains second';
    },
  }, tools, 12_000);
  const events: QueryEvent[] = [];
  assert.equal(await engine.submit('Read the second line', signal, event => events.push(event)), 'app.py:2 contains second');
  assert.deepEqual(events.map(event => event.phase), ['model', 'tool', 'result', 'model']);
  assert.deepEqual(events[1], { phase: 'tool', step: 1, name: 'read_file' });
  const result = events[2];
  assert.equal(result.phase, 'result');
  assert.equal(result.outcome, 'completed');
  assert.ok(result.elapsedMs >= 0);
  assert.ok(!JSON.stringify(events).includes('second'));
});

test('registry rejects out-of-scope paths, invalid arguments, and command requests', async () => {
  const tools = new ToolRegistry(new Map([['read_file', createFileReadTool(process.cwd())]]));
  const signal = new AbortController().signal;
  assert.equal((await tools.run({ tool: 'read_file', arguments: { path: '..\\private.txt' } }, signal)).outcome, 'scope_denied');
  assert.equal((await tools.run({ tool: 'read_file', arguments: { path: 'app.py', start: -1 } }, signal)).outcome, 'invalid_arguments');
  assert.equal((await tools.run({ tool: 'run_command', arguments: { argv: ['git', 'status'] } }, signal)).outcome, 'unknown_tool');
});

test('abort prevents model execution and environment settings reject remote Ollama', async () => {
  const controller = new AbortController();
  controller.abort();
  const engine = new QueryEngine({
    async complete() { assert.fail('Aborted request reached provider'); },
  }, new ToolRegistry(new Map()), 12000);
  await assert.rejects(engine.submit('run', controller.signal), { name: 'AbortError' });
  assert.throws(() => settingsFromEnv({ MERCURY_LLM_PROVIDER: 'ollama', MERCURY_OLLAMA_URL: 'http://example.com:11434' }), /loopback/);
});

test('DeepSeek is the default and uses only its dedicated key and endpoint', () => {
  assert.throws(() => settingsFromEnv({ MERCURY_LLM_API_KEY: 'compatible-key' }), /DEEPSEEK_API_KEY/);
  const settings = settingsFromEnv({ DEEPSEEK_API_KEY: 'test', MERCURY_LLM_URL: 'https://example.com' });
  assert.equal(settings.provider, 'deepseek');
  assert.equal(settings.model, 'deepseek-flash');
  assert.equal(settings.endpoint, 'https://api.deepseek.com/chat/completions');
  assert.equal(settingsFromEnv({ MERCURY_LLM_PROVIDER: 'ollama' }).provider, 'ollama');
});
