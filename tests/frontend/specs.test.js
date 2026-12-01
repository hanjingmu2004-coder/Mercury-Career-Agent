const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { once } = require('node:events');
const fs = require('node:fs/promises');
const { tmpdir } = require('node:os');
const { dirname, join, resolve } = require('node:path');
const { createInterface } = require('node:readline');
const { setTimeout: pause } = require('node:timers/promises');
const test = require('node:test');

test('desktop saves specs, runs tasks in order and stops at an incomplete result', async t => {
  const parent = await fs.realpath(tmpdir());
  const workspace = await fs.mkdtemp(join(parent, 'mercury-spec-test-'));
  const scripts = join(workspace, 'scripts');
  await fs.mkdir(scripts);
  for (const name of ['desktop.js', 'desktop-specs.js']) {
    await fs.copyFile(resolve(__dirname, '../../scripts', name), join(scripts, name));
  }
  await fs.writeFile(join(scripts, 'mercury.js'), `
    const rl = require('node:readline').createInterface({input: process.stdin});
    const emit = event => console.log('\\x1e' + JSON.stringify(event));
    const ready = () => emit({kind:'ready',mode:'act',provider:'ollama'});
    const finish = status => {
      if (status === 'completed') {
        emit({kind:'tool_result',text:'run_command',outcome:'completed',verification:true});
      }
      emit({kind:'answer',text:'Result'});
      emit({kind:'turn_status',status});
      ready();
    };
    ready();
    rl.on('line', line => {
      if (line.startsWith('\\x1edraft:')) {
        emit({kind:'answer',text:[
          '<!-- mercury:requirements -->','# Requirements',
          '<!-- mercury:design -->','# Design',
          '<!-- mercury:tasks -->','- [ ] Build',
          '<!-- mercury:end -->'
        ].join('\\n')});
        emit({kind:'turn_status',status:'completed'});
        return ready();
      }
      if (line === '\\x1eapproval:yes') return finish('completed');
      if (!line.startsWith('\\x1espec:')) return;
      const text = JSON.parse(line.slice(6));
      if (text.startsWith('Build')) return emit({kind:'approval',text:'Create generated file'});
      const status = text.startsWith('Second') ? 'unverified' : 'completed';
      emit({kind:'phase',phase:'model',step:1});
      emit({kind:'checklist',tasks:[{title:'Current task',status:'in_progress'}]});
      emit({kind:'delta',text:'Re'});
      emit({kind:'delta',text:'sult'});
      if (status === 'unverified') {
        emit({kind:'answer',text:'Claimed completion without verification'});
        emit({kind:'turn_status',status:'completed'});
        return ready();
      }
      finish(status);
    });
  `);
  const server = spawn(process.execPath, [join(scripts, 'desktop.js')], {
    env: { ...process.env, MERCURY_DESKTOP_PORT: '0' }, stdio: ['ignore', 'pipe', 'inherit'],
  });
  t.after(async () => {
    if (server.exitCode === null && server.signalCode === null) {
      const closed = once(server, 'exit');
      server.kill();
      await closed;
    }
    const directory = await fs.realpath(workspace);
    if (dirname(directory) === parent) await fs.rm(directory, { recursive: true, force: true });
  });
  const output = createInterface({ input: server.stdout });
  const [line] = await once(output, 'line');
  const base = line.match(/http:\/\/127\.0\.0\.1:\d+/)[0];
  const { token } = await fetch(base + '/api/config').then(response => response.json());
  const headers = { 'X-Mercury-Token': token, Origin: base, 'Content-Type': 'application/json' };
  const api = async (path, data) => {
    const response = await fetch(base + path, data ? { method: 'POST', headers, body: JSON.stringify(data) } : { headers });
    const body = await response.json();
    assert.equal(response.status, 200, JSON.stringify(body));
    return body;
  };
  const act = (action, options) => api('/api/action?id=test', { action, ...options });
  const until = async predicate => {
    for (let attempt = 0; attempt < 80; attempt++) {
      if (await predicate()) return;
      await pause(100);
    }
    assert.fail('Timed out waiting for task status');
  };
  const docs = {
    requirements: '# Acceptance', design: '# Design',
    tasks: '- [ ] First\n- [ ] Second\n- [ ] Third\n~~~markdown\n- [ ] Example only\n~~~\n',
  };
  const original = await act('connect');
  await until(async () => (await api('/api/events?id=test')).events.some(event => event.kind === 'ready'));
  assert.deepEqual((await api('/api/project?id=test')).paths, []);
  const project = join(workspace, 'data', 'desktop-projects', 'test');
  await fs.writeFile(join(project, 'generated.py'), 'print("isolated")\n');
  assert.deepEqual((await api('/api/project?id=test')).paths, ['generated.py']);
  assert.match((await api('/api/source?id=test&path=generated.py')).text, /isolated/);
  await api('/api/action?id=other', { action: 'connect' });
  assert.deepEqual((await api('/api/project?id=other')).paths, []);
  const crossProject = await fetch(base + '/api/source?id=other&path=generated.py', { headers });
  assert.equal(crossProject.status, 400);
  await api('/api/action?id=other', { action: 'close' });
  const created = await act('save-spec', { spec: 'example', docs });
  assert.equal(created.tasks.length, 3);
  await act('run-spec', { spec: 'example' });
  await until(async () => (await api('/api/specs?id=test&spec=example')).tasks[1].status === 'incomplete');
  const result = await api('/api/specs?id=test&spec=example');
  const events = (await api('/api/events?id=test')).events;
  assert.ok(events.some(event => event.kind === 'checklist' && event.tasks[0].status === 'in_progress'));
  assert.ok(events.some(event => event.kind === 'spec_progress' && event.tasks.some(task => task.status === 'done')));
  const firstDelta = events.findIndex(event => event.kind === 'delta');
  assert.equal(events[firstDelta].text, 'Result');
  assert.equal(events[firstDelta + 1].kind, 'tool_result');
  assert.deepEqual(result.tasks.map(task => task.status), ['done', 'incomplete', 'pending']);
  assert.match(result.docs.tasks, /\[x\] First/);
  await act('send', { text: 'Build a project', label: 'Saved project title', autoSpec: true });
  let generated;
  await until(async () => {
    generated = (await api('/api/specs?id=test')).ids.find(id => id.startsWith('project-'));
    return Boolean(generated);
  });
  const saved = await api('/api/specs?id=test&spec=' + generated);
  assert.equal(saved.tasks[0].title, 'Build');
  assert.equal(await fs.readFile(join(project, 'specs', generated, 'design.md'), 'utf8'), '# Design\n');
  await until(async () => (await api('/api/events?id=test')).events.some(event => event.kind === 'approval'));
  const autoEvents = (await api('/api/events?id=test')).events;
  const snapshot = await api(`/api/events?id=test&after=999&runtime=${original.runtime}`);
  assert.deepEqual(snapshot.events, []);
  assert.equal(snapshot.state.phase, 'approval');
  assert.equal(snapshot.state.approval, 'Create generated file');
  assert.ok(snapshot.state.approvalId);
  const staleApproval = await fetch(base + '/api/action?id=test', {
    method: 'POST', headers, body: JSON.stringify({ action: 'approve', approvalId: 'stale', allow: true }),
  });
  assert.equal(staleApproval.status, 409);
  assert.ok(autoEvents.some(event => event.kind === 'spec_created' && event.queued));
  assert.ok(autoEvents.some(event => event.kind === 'spec_task' && event.spec === generated));
  assert.equal((await api('/api/specs?id=test&spec=' + generated)).tasks[0].status, 'running');
  await act('approve', { allow: true, approvalId: snapshot.state.approvalId });
  await until(async () => (await api('/api/specs?id=test&spec=' + generated)).tasks[0].status === 'done');
  assert.ok((await api('/api/events?id=test')).events.some(event => event.kind === 'approval_sent' && event.allowed));
  await act('close');
  await until(async () => (await api('/api/events?id=test')).events.length === 0);
  const reconnected = await act('connect');
  assert.notEqual(reconnected.runtime, original.runtime);
  await until(async () => {
    const replay = await api(`/api/events?id=test&after=999&runtime=${original.runtime}`);
    return replay.runtime === reconnected.runtime && replay.events.some(event => event.kind === 'ready');
  });
  const stored = (await api('/api/projects')).projects.find(item => item.id === 'test');
  assert.equal(stored.title, 'Saved project title');
  assert.equal(stored.specId, generated);
});
