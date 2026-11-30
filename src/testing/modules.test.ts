import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtemp, realpath, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';

import { TurnHistory } from '../history.js';
import { UsageTracker } from '../cost-tracker.js';
import { Tasks } from '../tasks.js';
import { ToolRegistry } from '../tools.js';
import { createGlobTool } from '../tools/GlobTool/index.js';
import { createGrepTool } from '../tools/GrepTool/index.js';
import { createTaskCreateTool } from '../tools/TaskCreateTool/index.js';
import { createTaskUpdateTool } from '../tools/TaskUpdateTool/index.js';

test('saved turns reopen, are workspace scoped, and reject stale updates', async t => {
  const root = await mkdtemp(join(tmpdir(), 'mercury-history-'));
  t.after(() => rm(root, { recursive: true, force: true }));
  const session = await TurnHistory.open(root, 'workspace-a');
  await session.append([{ role: 'user', content: 'First turn' }]);
  const fresh = await TurnHistory.open(root, 'workspace-a', session.id);
  assert.deepEqual(fresh.turns, session.turns);
  await fresh.append([{ role: 'user', content: 'Second turn' }]);
  await assert.rejects(session.append([{ role: 'user', content: 'Stale' }]), /changed elsewhere/);
  await assert.rejects(TurnHistory.open(root, 'workspace-b', session.id), /another workspace/);
});

test('glob and grep support literal options, non-ignored files, pages and no match', async t => {
  const root = await realpath(await mkdtemp(join(tmpdir(), 'mercury-search-')));
  t.after(() => rm(root, { recursive: true, force: true }));
  execFileSync('git', ['init', '--quiet'], { cwd: root });
  await writeFile(join(root, '.gitignore'), 'hidden.ts\n');
  await writeFile(join(root, 'a.ts'), 'first\r\n--needle\r\n');
  await writeFile(join(root, 'b.ts'), '--needle\n');
  await writeFile(join(root, 'hidden.ts'), '--needle\n');
  const tools = new ToolRegistry(new Map([
    ['glob', createGlobTool(root)], ['grep', createGrepTool(root)],
  ]));
  const signal = new AbortController().signal;
  const glob = await tools.run({ tool: 'glob', arguments: { pattern: '**/*.ts', limit: 1 } }, signal);
  assert.deepEqual(glob.data, { paths: ['a.ts'], nextOffset: 1 });
  const grep = await tools.run({ tool: 'grep', arguments: { query: '--needle', limit: 1 } }, signal);
  assert.deepEqual(grep.data, {
    matches: [{ path: 'a.ts', line: 2, text: '--needle' }], nextOffset: 1,
  });
  assert.deepEqual((await tools.run({ tool: 'grep', arguments: { query: 'unmatched' } }, signal)).data,
    { matches: [], nextOffset: null });
  assert.equal((await tools.run({ tool: 'glob', arguments: { pattern: '../*.ts' } }, signal)).outcome,
    'scope_denied');
});

test('plan mode supports checklist updates in session memory', async () => {
  const tasks = new Tasks();
  const tools = new ToolRegistry(new Map([
    ['task_create', createTaskCreateTool(tasks)], ['task_update', createTaskUpdateTool(tasks)],
  ]));
  const signal = new AbortController().signal;
  assert.equal((await tools.run({ tool: 'task_create', arguments: { subject: 'Inspect' } }, signal)).outcome,
    'completed');
  await tools.run({ tool: 'task_update', arguments: { id: '1', status: 'completed' } }, signal);
  assert.equal(tasks.get('1').status, 'completed');
});

test('usage accounting distinguishes reported and unreported token counts', () => {
  const usage = new UsageTracker();
  usage.record({ input: 10, output: 3 });
  usage.record();
  usage.record({ input: 0, output: 0 });
  assert.deepEqual(usage.report(), {
    inputTokens: 10, outputTokens: 3, measuredRequests: 2, unreportedRequests: 1,
  });
});
