const { execFile, spawn, spawnSync } = require('node:child_process');
const { randomBytes } = require('node:crypto');
const { existsSync, lstatSync, mkdirSync, readFileSync, readdirSync, realpathSync, renameSync, unlinkSync, writeFileSync } = require('node:fs');
const { open, readFile, realpath } = require('node:fs/promises');
const { createServer } = require('node:http');
const { isAbsolute, join, relative } = require('node:path');
const { createInterface } = require('node:readline');
const { specStore, draftDocuments } = require('./desktop-specs.js');

const root = join(__dirname, '..');
const sourceFile = /\.(?:py|tsx?|jsx?|json|md|txt|html|css|toml|ya?ml|svg|sh|ps1|ini|sql|rs|go|java|c|cpp|h|cs)$/i;
const projectDotfiles = new Set(['.gitignore', '.editorconfig', '.github']);
const token = randomBytes(24).toString('hex');
const chats = new Map();
const specOwners = new Map();
const ownerKey = (id, spec) => id + '/' + spec;
const projectEnvironment = Object.fromEntries(Object.entries(process.env).filter(([key]) =>
  !/^GIT_(?:DIR|WORK_TREE|INDEX_FILE|COMMON_DIR|OBJECT_DIRECTORY|ALTERNATE_OBJECT_DIRECTORIES)$/i.test(key)
));

function validateProjectId(id) {
  if (!/^[a-z0-9][a-z0-9-]{0,63}$/.test(id) || /^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])$/.test(id)) {
    throw new Error('项目 ID 无效。');
  }
}

function resolveDirectory(parent, name, create = true) {
  const directory = join(parent, name);
  if (!existsSync(directory)) {
    if (!create) return null;
    mkdirSync(directory);
  }
  if (!lstatSync(directory).isDirectory() || realpathSync(directory) !== directory) {
    throw new Error('项目目录不能是链接。');
  }
  return directory;
}

function projectWorkspace(id) {
  validateProjectId(id);
  const data = resolveDirectory(realpathSync(root), 'data');
  const home = resolveDirectory(data, 'desktop-projects');
  const workspace = resolveDirectory(home, id);
  const metadata = join(workspace, '.git');
  const existing = existsSync(metadata);
  if (!existing) {
    const result = spawnSync('git', ['init', '--quiet', '--template='], {
      cwd: workspace, env: projectEnvironment, windowsHide: true, timeout: 5000, stdio: 'ignore',
    });
    if (result.status !== 0) throw new Error('初始化项目失败，请确认 Git 可用。');
  }
  if (!lstatSync(metadata).isDirectory() || realpathSync(metadata) !== metadata) {
    throw new Error('项目 Git 元数据目录不可用。');
  }
  return { workspace, existing };
}

function projectRecord(id, patch) {
  validateProjectId(id);
  const data = resolveDirectory(realpathSync(root), 'data', Boolean(patch));
  const folder = data && resolveDirectory(data, 'desktop-project-index', Boolean(patch));
  if (!folder) return {};
  const file = join(folder, id + '.json');
  let previous = {};
  if (existsSync(file)) {
    const stat = lstatSync(file);
    if (!stat.isFile() || stat.size > 16 * 1024) throw new Error('项目历史记录不可用。');
    previous = JSON.parse(readFileSync(file, 'utf8'));
  }
  if (!patch) return previous;
  const record = { ...previous, ...patch, updated: Date.now() };
  const temp = file + '.' + randomBytes(6).toString('hex') + '.tmp';
  try {
    writeFileSync(temp, JSON.stringify(record), { flag: 'wx' });
    renameSync(temp, file);
  } finally {
    if (existsSync(temp)) unlinkSync(temp);
  }
  return record;
}

function listProjects() {
  const data = resolveDirectory(realpathSync(root), 'data', false);
  const home = data && resolveDirectory(data, 'desktop-projects', false);
  if (!home) return [];
  const result = [];
  for (const entry of readdirSync(home, { withFileTypes: true })) {
    if (!entry.isDirectory()) continue;
    try {
      validateProjectId(entry.name);
      const workspace = resolveDirectory(home, entry.name, false);
      const git = join(workspace, '.git');
      if (!existsSync(git) || !lstatSync(git).isDirectory() || realpathSync(git) !== git) continue;
      const record = projectRecord(entry.name);
      if (!record.title && !readdirSync(workspace).some(name => name !== '.git')) continue;
      result.push({
        id: entry.name, title: record.title || '项目 ' + entry.name.slice(0, 8),
        session: record.session, specId: record.specId,
        updated: record.updated || lstatSync(workspace).mtimeMs,
      });
    } catch { /* Skip broken or unrelated directories without hiding other projects. */ }
  }
  return result.sort((a, b) => b.updated - a.updated).slice(0, 100);
}
const files = new Map([
  ['/', ['desktop/index.html', 'text/html']],
  ['/desktop.css', ['desktop/desktop.css', 'text/css']],
  ['/desktop.js', ['desktop/desktop.js', 'text/javascript']],
  ['/assets/mercury-orbit.png', ['assets/mercury-orbit.png', 'image/png']],
  ['/assets/mercury-pixel.ttf', ['assets/mercury-pixel.ttf', 'font/ttf']],
]);
// A running server keeps its frontend and API on the same version.
const staticAssets = new Map([...files].map(([route, [file, type]]) => [
  route, { type, body: readFile(join(root, 'frontend', file)).catch(() => null) },
]));

function projectFiles(workspace) {
  return new Promise((resolve, reject) => {
    execFile('git', ['ls-files', '-z', '--cached', '--others', '--exclude-standard'], {
      cwd: workspace, env: projectEnvironment, windowsHide: true, maxBuffer: 2 * 1024 * 1024, timeout: 5000,
    }, (error, stdout) => {
      if (error) return reject(error);
      const paths = [...new Set(stdout.split('\0'))].filter(path => path &&
        !path.split('/').some(part => (/^\./.test(part) && !projectDotfiles.has(part)) ||
          /credential|secret|password/i.test(part)));
      resolve({ paths: paths.slice(0, 4000), truncated: paths.length > 4000 });
    });
  });
}

async function projectSource(workspace, path) {
  if (!path || !(await projectFiles(workspace)).paths.includes(path)) throw new Error('文件不在可预览列表中。');
  if (!sourceFile.test(path) && !projectDotfiles.has(path.split('/').at(-1))) {
    throw new Error('该文件类型当前只在资源管理器中显示。');
  }
  const base = await realpath(workspace);
  const target = await realpath(join(workspace, path));
  const local = relative(base, target);
  // Reject links and junctions that resolve to a different workspace path.
  if (isAbsolute(local) || local.replaceAll('\\', '/') !== path) throw new Error('无法预览链接指向的文件。');
  const file = await open(target, 'r');
  try {
    const stat = await file.stat();
    const limit = 128 * 1024;
    if (!stat.isFile() || stat.size > limit) throw new Error('仅支持 128 KB 以内的源码文本。');
    const bytes = Buffer.alloc(limit + 1);
    const { bytesRead } = await file.read(bytes, 0, bytes.length, 0);
    if (bytesRead > limit || bytes.subarray(0, bytesRead).includes(0)) throw new Error('文件不是可预览的文本。');
    return { path, text: new TextDecoder('utf-8', { fatal: true }).decode(bytes.subarray(0, bytesRead)) };
  } finally {
    await file.close();
  }
}

function sendTask(chat, text, kind = 'task') {
  chat.gate = 'busy';
  chat.child.stdin.write(`\x1e${kind}:` + JSON.stringify(text) + '\n');
}

function startProjectDraft(chat, text) {
  chat.projectDraft = { id: 'project-' + randomBytes(5).toString('hex'), develop: chat.mode === 'act' };
  chat.emit({ kind: 'spec_drafting' });
  sendTask(chat,
    '根据用户需求生成规格，用独立行依次输出 <!-- mercury:requirements -->、' +
    '<!-- mercury:design -->、<!-- mercury:tasks --> 和 <!-- mercury:end -->。' +
    '每段使用 Markdown，任务段至少包含一个 - [ ] 待办，任务标题互不重复。' +
    '只输出规格草稿。\n\n' + text,
    'draft',
  );
}

function finishProjectDraft(chat, status) {
  const draft = chat.projectDraft;
  if (!draft) return;
  chat.projectDraft = null;
  if (status !== 'completed' || !draft.text || draft.cancelled) {
    chat.emit({ kind: 'notice', text: '规格未保存。本轮起草没有完成。' });
    return;
  }
  try {
    const docs = draftDocuments(draft.text);
    if (!/^\s*[-*]\s+\[ \]\s+\S/m.test(docs.tasks)) throw new Error('规格草稿中没有待办。');
    chat.specs.save(draft.id, docs);
    chat.projectSpec = draft.id;
  } catch (error) {
    chat.emit({ kind: 'notice', text: '规格未保存。' + error.message });
    return;
  }
  try { projectRecord(chat.id, { specId: draft.id }); }
  catch (error) { chat.emit({ kind: 'notice', text: '项目索引未更新。' + error.message }); }
  let queued = false;
  if (draft.develop) {
    try { scheduleSpec(chat, draft.id); queued = true; }
    catch (error) { chat.emit({ kind: 'notice', text: '自动开发未启动。' + error.message }); }
  }
  chat.emit({ kind: 'spec_created', spec: draft.id, queued, text: `已保存规格到 specs/${draft.id}/` });
}

function scheduleSpec(chat, specId, taskId) {
  const key = ownerKey(chat.id, specId);
  if (chat.schedule || specOwners.has(key)) throw new Error('此规格已在执行。');
  const spec = chat.specs.get(specId);
  const tasks = spec.tasks.filter(task =>
    ['pending', 'failed', 'incomplete', 'blocked', 'interrupted', 'cancelled'].includes(task.status)
    && (!taskId || taskId === task.id));
  if (!tasks.length) throw new Error('没有可运行的待办任务。');
  chat.specs.setStatus(spec.id, tasks.map(task => task.id), 'queued');
  specOwners.set(key, chat.id);
  chat.schedule = { spec: spec.id, pending: tasks };
  emitSpecProgress(chat, spec.id);
}

function emitSpecProgress(chat, spec) {
  const tasks = chat.specs.get(spec).tasks.map(({ id, title, status }) => ({ id, title, status }));
  chat.emit({ kind: 'spec_progress', spec, tasks });
}

function endSchedule(chat, status) {
  const queue = chat.schedule;
  if (!queue) return;
  try {
    if (queue.active) chat.specs.setStatus(queue.spec, [queue.active.id], status);
    chat.specs.setStatus(queue.spec, queue.pending.map(task => task.id), 'pending');
    emitSpecProgress(chat, queue.spec);
  } finally {
    specOwners.delete(ownerKey(chat.id, queue.spec));
    chat.schedule = null;
  }
}

function advanceSchedule(chat) {
  const queue = chat.schedule;
  if (!queue) return;
  if (chat.mode !== 'act' || (queue.stop && !queue.active)) {
    return endSchedule(chat, 'interrupted');
  }
  if (queue.active) {
    const success = queue.outcome === 'completed' && queue.verified && !queue.stop && !queue.denied;
    if (!success) {
      if (queue.outcome === 'completed' && !queue.verified && !queue.stop && !queue.denied) {
        chat.emit({ kind: 'notice', text: '缺少成功的验证回执，任务保留为未完成。' });
      }
      return endSchedule(chat, queue.stop ? 'interrupted' : queue.denied ? 'blocked' :
        queue.outcome === 'completed' ? 'incomplete' : queue.outcome || 'interrupted');
    }
    chat.specs.complete(queue.spec, queue.active.id);
    queue.active = null;
  }
  const task = queue.pending.shift();
  if (!task) return endSchedule(chat, 'pending');
  queue.active = task;
  queue.outcome = '';
  queue.verified = false;
  chat.specs.setStatus(queue.spec, [task.id], 'running');
  emitSpecProgress(chat, queue.spec);
  const prefix = `specs/${queue.spec}`;
  const text = `${task.title}\n\n规格任务。先读取 ${prefix}/requirements.md 和 ${prefix}/design.md，` +
    '只处理当前任务，保留其他任务的改动。先确认验收条件和相关实现，再执行必要修改。已有实现满足规格时直接复验。' +
    '确认实现后，下一步调用 run_command 运行项目已有的相关测试、构建或类型检查。' +
    '验证失败时根据实际输出修复并重验。拿到成功回执后汇报，无法验证时说明具体阻塞。';
  chat.emit({ kind: 'spec_task', text: task.title, spec: queue.spec, task: task.id });
  sendTask(chat, text, 'spec');
}

function start(id, resume) {
  if (chats.size >= 8) throw new Error('最多保留 8 个活跃会话，请关闭不用的会话。');
  const { workspace, existing } = projectWorkspace(id);
  const specs = specStore(workspace);
  const record = projectRecord(id);
  const projectSpec = record.specId ?? specs.list().find(spec => spec.startsWith('project-'));
  const child = spawn(process.execPath, [
    join(__dirname, 'mercury.js'), '--act', '--ink', '--workspace', workspace,
    ...(existing ? (resume ? ['--resume', resume] : ['--resume-if-present']) : []),
  ], {
    cwd: root, windowsHide: true, env: { ...projectEnvironment, PYTHONUNBUFFERED: '1', PYTHONIOENCODING: 'utf-8' },
  });
  const chat = {
    id, workspace, specs, projectSpec, child, events: [], next: 0, gate: 'starting',
    runtime: randomBytes(12).toString('hex'),
  };
  chats.set(id, chat);
  const emit = event => {
    chat.events.push({ ...event, seq: ++chat.next });
    if (chat.events.length > 1500) chat.events.shift();
  };
  chat.emit = emit;
  let pendingDelta = '';
  let deltaTimer;
  const flushDelta = () => {
    clearTimeout(deltaTimer);
    deltaTimer = undefined;
    if (pendingDelta) emit({ kind: 'delta', text: pendingDelta });
    pendingDelta = '';
  };
  createInterface({ input: child.stdout }).on('line', line => {
    if (!line.startsWith('\x1e')) return emit({ kind: 'notice', text: line });
    let event;
    try { event = JSON.parse(line.slice(1)); } catch { return; }
    if (event.kind === 'delta') {
      pendingDelta += event.text;
      deltaTimer ??= setTimeout(flushDelta, 60);
      return;
    }
    flushDelta();
    if (event.kind === 'ready') {
      chat.gate = 'ready';
      chat.provider = event.provider;
      chat.mode = event.mode;
      chat.session = event.session;
      if (event.session) {
        try { projectRecord(id, { session: event.session }); }
        catch (error) { emit({ kind: 'notice', text: '项目索引未更新。' + error.message }); }
      }
    }
    if (event.kind === 'approval') {
      chat.gate = 'approval';
      chat.approval = event.text;
      chat.approvalId = event.approvalId = randomBytes(12).toString('hex');
    }
    if (event.kind === 'turn_status' && chat.schedule) chat.schedule.outcome = event.status;
    if (event.kind === 'tool_result' && chat.schedule?.active) {
      if (event.outcome === 'completed' && ['create_file', 'edit_file', 'edit_files'].includes(event.text)) {
        chat.schedule.verified = false;
      }
      if (event.text === 'run_command' && typeof event.verification === 'boolean') {
        chat.schedule.verified = event.verification;
      }
    }
    if (event.kind === 'answer' && chat.projectDraft) chat.projectDraft.text = event.text;
    emit(event);
    if (event.kind === 'turn_status' && chat.projectDraft) finishProjectDraft(chat, event.status);
    if (event.kind === 'ready' && chat.schedule) {
      try { advanceSchedule(chat); }
      catch (error) {
        try { endSchedule(chat, 'interrupted'); } catch {}
        emit({ kind: 'notice', text: error.message });
      }
    }
  });
  createInterface({ input: child.stderr }).on('line', text => {
    if (text.trim()) emit({ kind: 'notice', text });
  });
  child.stdin.on('error', () => {});
  child.on('error', () => emit({ kind: 'notice', text: '无法启动 Mercury 运行时。' }));
  child.on('close', code => {
    flushDelta();
    chat.gate = 'closed';
    try { endSchedule(chat, 'interrupted'); }
    catch (error) { emit({ kind: 'notice', text: error.message }); }
    emit({ kind: 'closed', code });
    if (chat.closing && chats.get(id) === chat) chats.delete(id);
  });
  return chat;
}

function respond(res, code, data) {
  res.writeHead(code, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
  res.end(JSON.stringify(data));
}

const server = createServer(async (req, res) => {
  const address = `127.0.0.1:${server.address().port}`;
  const origin = 'http://' + address;
  if (req.headers.host !== address || req.headers['sec-fetch-site'] === 'cross-site') {
    return respond(res, 403, { error: '仅接受本机工作台访问。' });
  }
  let url;
  try { url = new URL(req.url, origin); }
  catch { return respond(res, 400, { error: '请求地址无效。' }); }
  if (req.method === 'GET' && staticAssets.has(url.pathname)) {
    const { type, body: content } = staticAssets.get(url.pathname);
    const body = await content;
    if (body) {
      res.writeHead(200, {
        'Content-Type': type + (type.startsWith('text/') ? '; charset=utf-8' : ''),
        'Content-Security-Policy': "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
        'X-Content-Type-Options': 'nosniff',
        'Cache-Control': 'no-cache',
      });
      return res.end(body);
    } else return respond(res, 404, { error: '页面资源不存在。' });
  }
  if (req.method === 'GET' && url.pathname === '/api/config') return respond(res, 200, { token });
  if (req.headers['x-mercury-token'] !== token) return respond(res, 403, { error: '工作台连接已失效。' });
  if (req.method === 'GET' && url.pathname === '/api/projects') {
    try { return respond(res, 200, { projects: listProjects() }); }
    catch (error) { return respond(res, 400, { error: error.message }); }
  }
  const id = url.searchParams.get('id');
  if (!/^[a-z0-9][a-z0-9-]{0,63}$/.test(id ?? '')) return respond(res, 400, { error: '项目 ID 无效。' });
  let chat = chats.get(id);
  if (req.method === 'GET' && url.pathname === '/api/specs') {
    if (!chat) return respond(res, 409, { error: '项目尚未连接。' });
    try {
      const spec = url.searchParams.get('spec');
      return respond(res, 200, spec ? chat.specs.get(spec) : { ids: chat.specs.list() });
    } catch (error) { return respond(res, 400, { error: error.message }); }
  }
  if (req.method === 'GET' && (url.pathname === '/api/project' || url.pathname === '/api/source')) {
    if (!chat) return respond(res, 409, { error: '项目尚未连接。' });
    try {
      const data = url.pathname === '/api/project' ? await projectFiles(chat.workspace) :
        await projectSource(chat.workspace, url.searchParams.get('path'));
      return respond(res, 200, data);
    } catch (error) { return respond(res, 400, { error: error.message }); }
  }
  if (req.method === 'GET' && url.pathname === '/api/events') {
    const runtime = url.searchParams.get('runtime');
    const after = runtime && runtime !== chat?.runtime ? 0 : Number(url.searchParams.get('after')) || 0;
    const state = chat ? {
      phase: chat.gate,
      approval: chat.gate === 'approval' ? chat.approval : undefined,
      approvalId: chat.gate === 'approval' ? chat.approvalId : undefined,
      activity: chat.gate === 'busy' ?
        chat.events.findLast(item => ['phase', 'tool', 'tool_result', 'spec_task', 'approval_sent'].includes(item.kind)) : undefined,
    } : { phase: 'offline' };
    return respond(res, 200, {
      runtime: chat?.runtime, state, events: chat?.events.filter(item => item.seq > after) ?? [],
    });
  }
  if (req.method !== 'POST' || url.pathname !== '/api/action' || req.headers.origin !== origin) {
    return respond(res, 404, { error: '操作不可用。' });
  }
  try {
    let raw = '';
    req.setEncoding('utf8');
    for await (const chunk of req) {
      raw += chunk;
      if (raw.length > 400000) return respond(res, 413, { error: '输入过长。' });
    }
    const data = JSON.parse(raw);
    if (data.action === 'save-spec') {
      if (!chat) throw new Error('项目尚未连接。');
      if (specOwners.has(ownerKey(id, data.spec))) throw new Error('规格正在执行，请等待队列停止后再修改。');
      const spec = chat.specs.save(data.spec, data.docs, data.revision);
      emitSpecProgress(chat, spec.id);
      return respond(res, 200, spec);
    }
    if (data.action === 'connect') {
      if (chat?.closing) throw new Error('上一个运行时正在收尾，请稍后重新打开项目。');
      let reset = false;
      if (!chat || chat.gate === 'closed') {
        if (data.resume && !/^[a-f0-9]{32}$/.test(data.resume)) throw new Error('恢复 ID 无效。');
        if (chat) chats.delete(id);
        chat = start(id, data.resume);
        reset = true;
      }
      return respond(res, 200, {
        ok: true, reset, phase: chat.gate, provider: chat.provider, mode: chat.mode,
        approval: chat.gate === 'approval' ? chat.approval : undefined, session: chat.session,
        approvalId: chat.gate === 'approval' ? chat.approvalId : undefined,
        specId: chat.projectSpec, runtime: chat.runtime,
      });
    } else if (data.action === 'send' && chat?.gate === 'ready') {
      if (typeof data.text !== 'string' || !data.text.trim() || data.text.length > 6500) throw new Error('消息无效。');
      const record = projectRecord(id);
      if (!record.title) {
        const title = (typeof data.label === 'string' ? data.label : data.text).trim().replace(/\s+/g, ' ').slice(0, 64);
        projectRecord(id, { title: title || '新项目' });
      }
      if (data.autoSpec === true && !chat.projectSpec && !data.text.trim().startsWith('/')) {
        startProjectDraft(chat, data.text);
      } else sendTask(chat, data.text);
    } else if (data.action === 'run-spec' && chat?.gate === 'ready' && chat.mode === 'act') {
      scheduleSpec(chat, data.spec, data.task);
      try { advanceSchedule(chat); }
      catch (error) { endSchedule(chat, 'interrupted'); throw error; }
    } else if (data.action === 'approve' && chat?.gate === 'approval') {
      if (data.approvalId !== chat.approvalId || typeof data.allow !== 'boolean') {
        return respond(res, 409, { error: '审批请求已变化，请检查当前操作。' });
      }
      chat.gate = 'busy';
      if (chat.schedule && data.allow !== true) chat.schedule.denied = true;
      chat.child.stdin.write(data.allow === true ? '\x1eapproval:yes\n' : '\x1eapproval:no\n');
      chat.emit({ kind: 'approval_sent', allowed: data.allow });
    } else if (data.action === 'stop' && ['busy', 'approval'].includes(chat?.gate)) {
      chat.gate = 'busy';
      if (chat.schedule) chat.schedule.stop = true;
      if (chat.projectDraft) chat.projectDraft.cancelled = true;
      chat.child.stdin.write('\x1ecancel\n');
    } else if (data.action === 'close' && chat) {
      if (chat.schedule || chat.projectDraft) {
        if (chat.schedule) chat.schedule.stop = true;
        if (chat.projectDraft) chat.projectDraft.cancelled = true;
        chat.child.stdin.write('\x1ecancel\n');
      }
      if (chat.gate === 'closed') chats.delete(id);
      else {
        chat.closing = true;
        chat.child.stdin.end();
      }
    } else {
      return respond(res, 409, { error: '请等待当前任务结束，或重新连接。' });
    }
    return respond(res, 200, { ok: true });
  } catch (error) {
    return respond(res, 400, { error: error.message });
  }
});

const requestedPort = process.env.MERCURY_DESKTOP_PORT;
let usedFallback = false;
server.on('error', error => {
  if (error.code === 'EADDRINUSE' && !requestedPort && !usedFallback) {
    usedFallback = true;
    server.listen(0, '127.0.0.1');
    return;
  }
  console.error('Mercury Desktop:', error.message);
  process.exitCode = 1;
});
server.on('listening', () => {
  console.log(`Mercury Desktop  http://127.0.0.1:${server.address().port}`);
});
server.listen(Number(requestedPort || 4321), '127.0.0.1');
process.on('SIGINT', () => {
  for (const { child } of chats.values()) child.stdin.end('\x1ecancel\n');
  server.close();
});
