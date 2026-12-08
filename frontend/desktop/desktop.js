'use strict';

const byId = id => document.getElementById(id);
const shell = document.querySelector('.shell');
const storageKey = 'mercury-desktop-projects-v2';
const outcomes = {
  completed: '完成', invalid_arguments: '参数无效', invalid_request: '请求无效',
  approval_denied: '审批被拒绝', policy_denied: '策略拒绝', execution_error: '执行失败',
  mode_blocked: '当前模式不允许', hook_blocked: '钩子拦截', cancelled: '已取消',
  inspection_limit: '检查额度已用完，执行额度仍可用',
  verification_required: '已进入当前任务验证阶段',
};

function loadHistory() {
  try {
    const history = JSON.parse(localStorage.getItem(storageKey));
    return Array.isArray(history) ? history : [];
  } catch { return []; }
}

const chats = loadHistory().slice(0, 40).map(chat => ({
  ...chat, events: [], cursor: chat.cursor || 0, phase: 'offline', connected: false,
}));
let active;
let token;
let comparisonId = '';
let projectPaths = [];
let projectMode = false;
let openedSource = '';
let attachedPath = '';
let selectedSpec = null;
let specDirty = false;
let lastSpecPoll = 0;
const specDocuments = ['requirements', 'design', 'tasks'];
const specStatuses = {
  pending: '待执行', queued: '已排队', running: '执行中', done: '已完成',
  in_progress: '进行中', incomplete: '未完成', failed: '失败', blocked: '受阻',
  cancelled: '已取消', interrupted: '已中断',
};
let codeRequest = 0;
const tabs = new Map();
const expanded = new Set(['mercury', 'mercury/query']);
let sourceLines = [];
let selectedLine = 1;
let matches = [];
let matchIndex = 0;
const current = () => chats.find(chat => chat.id === active);

function saveHistory() {
  const records = chats.slice(0, 40).map(({ id, title, messages, session, runtime, cursor, specId, checklist, specTasks }) =>
    ({ id, title, messages: messages.slice(-80), session, runtime, cursor, specId, checklist, specTasks }));
  try { localStorage.setItem(storageKey, JSON.stringify(records)); } catch {}
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function traceRows(steps) {
  if (!Array.isArray(steps)) return [];
  return steps.filter(text => typeof text === 'string' && text.trim()).map(text => {
    const row = element('li', undefined, 'trace-row');
    const kind = /拒绝|失败|无效|中断/.test(text) ? 'error' :
      /批准|确认|审批/.test(text) ? 'approval' :
      /执行|完成|退出码/.test(text) ? 'tool' : 'phase';
    row.dataset.kind = kind;
    row.append(element('span', text.trim(), 'trace-label'));
    return row;
  });
}

function renderSessions() {
  const filter = byId('search').value.toLowerCase().trim();
  const rows = chats.filter(chat => chat.title.toLowerCase().includes(filter)).map(chat => {
    const row = element('div', undefined, 'session' + (chat.id === active ? ' active' : ''));
    const select = element('button', chat.title, 'select');
    select.type = 'button';
    if (chat.id === active) select.setAttribute('aria-current', 'true');
    select.addEventListener('click', () => {
      byId('chat-dialog').close();
      void selectChat(chat);
    });
    const remove = element('button', '×', 'remove');
    remove.type = 'button';
    remove.setAttribute('aria-label', '关闭项目运行时 ' + chat.title);
    remove.hidden = !chat.connected && chat.id !== active;
    remove.addEventListener('click', () => void closeChat(chat));
    row.append(select, remove);
    return row;
  });
  byId('sessions').replaceChildren(...rows);
}

function render() {
  const chat = current();
  if (!chat) return;
  const scroller = byId('conversation');
  const keepBottom = scroller.scrollHeight - scroller.clientHeight - scroller.scrollTop < 70;
  byId('title').textContent = chat.title;
  byId('project-name').textContent = chat.title;
  byId('welcome').hidden = projectMode || chat.messages.length > 0 || Boolean(chat.draft);
  byId('messages').replaceChildren(...chat.messages.map(messageCard));
  const live = byId('live-answer');
  const draft = (chat.draft || '').replace(/\n(?:[^\S\n]*\n){2,}/g, '\n\n').trim();
  live.hidden = !draft;
  if (draft) {
    const card = messageCard({ role: 'assistant', text: draft.replace(/^\s*<!-- mercury:[a-z]+ -->\s*$/gm, '') });
    card.append(element('span', undefined, 'live-caret'));
    live.replaceChildren(card);
  } else live.replaceChildren();
  const steps = traceRows(chat.turnEvents);
  byId('turn-activity').hidden = !steps.length;
  byId('turn-summary').textContent = `执行过程 · ${steps.length} 项`;
  byId('turn-events').replaceChildren(...steps);
  renderChecklists(chat);
  if (keepBottom) scroller.scrollTop = scroller.scrollHeight;
  byId('status').textContent = chat.status || '准备工作台';
  const connectionStatus = byId('connection-status');
  connectionStatus.hidden = !['offline', 'closed', 'starting'].includes(chat.phase);
  connectionStatus.textContent = chat.status || '正在连接运行时';
  byId('provider').textContent = chat.provider ?
    `${chat.provider === 'ollama' ? 'Ollama 本地' : chat.provider === 'deepseek' ? 'DeepSeek' : '兼容 API'} · ${chat.mode === 'plan' ? '计划模式' : '编码模式'}` :
    '本地工作台';
  const approval = byId('approval');
  const showApproval = chat.phase === 'approval';
  const newlyShown = approval.hidden && showApproval;
  approval.hidden = !showApproval;
  byId('approval-text').textContent = chat.approval || '';
  if (newlyShown) approval.scrollIntoView({ block: 'nearest' });
  byId('stop').hidden = !['busy', 'approval'].includes(chat.phase);
  byId('send').disabled = chat.phase !== 'ready' || !byId('prompt').value.trim();
  byId('activity').replaceChildren(...chat.events.map(item => element(
    'div', item.text, 'event' + (item.ok === undefined ? '' : item.ok ? ' ok' : ' bad'),
  )));
  byId('activity').scrollTop = byId('activity').scrollHeight;
  const compare = byId('compare');
  const others = chats.filter(item => item.id !== active);
  const candidate = others.find(item => item.id === comparisonId);
  compare.replaceChildren(new Option('当前工具记录', ''), ...others.map(
    item => new Option('对照 · ' + item.title, item.id),
  ));
  compare.value = candidate?.id ?? '';
  compare.disabled = chat.phase === 'approval';
  const compareVisible = candidate && chat.phase !== 'approval';
  byId('activity').hidden = Boolean(compareVisible);
  byId('comparison').hidden = !compareVisible;
  if (compareVisible) byId('comparison').replaceChildren(
    ...candidate.messages.map(messageCard),
    ...(candidate.messages.length ? [] : [element('p', '这段会话还没有消息。')]),
  );
}

function messageCard(message) {
  const card = element('article', undefined, 'message ' + message.role);
  card.append(element('strong', message.role === 'user' ? '你' : 'MERCURY'));
  for (const [index, part] of message.text.split(/```(?:[^\n]*\n)?/).entries()) {
    if (part.trim()) card.append(element(index % 2 ? 'pre' : 'p', part.trim()));
  }
  const steps = traceRows(message.steps);
  if (steps.length) {
    const trace = element('details', undefined, 'saved-trace');
    const list = element('ol');
    list.append(...steps);
    trace.append(element('summary', `执行轨迹 · ${steps.length} 项`), list);
    card.append(trace);
  }
  return card;
}

function renderChecklists(chat) {
  const groups = { 'project-progress': chat.specTasks, 'turn-checklist': chat.checklist };
  byId('live-checklists').hidden = !Object.values(groups).some(tasks => tasks?.length);
  for (const [id, list] of Object.entries(groups)) {
    const section = byId(id);
    const tasks = list ?? [];
    section.hidden = !tasks.length;
    section.querySelector('h3').textContent = `${id === 'project-progress' ? '规格任务' : '本轮待办'} · ${tasks.filter(task => task.status === 'done').length}/${tasks.length}`;
    section.querySelector('ul').replaceChildren(...tasks.slice(0, 100).map(task => {
      const row = element('li');
      row.append(element('span', task.title), element('small', specStatuses[task.status] || task.status));
      return row;
    }));
  }
}

function archiveReply(chat, text) {
  chat.messages.push({ role: 'assistant', text, steps: chat.turnEvents ?? [] });
  chat.turnEvents = [];
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options, headers: { 'X-Mercury-Token': token, 'Content-Type': 'application/json' },
  });
  const body = await response.json();
  if (!response.ok) throw new Error(body.error || '无法连接运行时。');
  return body;
}

const action = (chat, name, data = {}) => api('/api/action?id=' + chat.id, {
  method: 'POST', body: JSON.stringify({ action: name, ...data }),
});
const projectApi = (path, query = {}, chat = current()) =>
  api(path + '?' + new URLSearchParams({ id: chat.id, ...query }));

function clearProjectView() {
  projectPaths = [];
  expanded.clear();
  tabs.clear();
  openedSource = '';
  sourceLines = [];
  attachedPath = '';
  selectedSpec = null;
  specDirty = false;
  codeRequest++;
  byId('file-search').value = '';
  byId('source-path').textContent = '代码预览';
  byId('source-status').textContent = '只读预览';
  byId('source').replaceChildren();
  byId('source').hidden = byId('code-find').hidden = byId('minimap').hidden = true;
  byId('project-home').hidden = false;
  byId('find-source').disabled = byId('add-context').disabled = byId('refresh-source').disabled = true;
  renderTabs();
  renderTree();
  renderAttachment();
}

async function selectChat(chat) {
  if (active !== chat.id) clearProjectView();
  active = chat.id;
  renderSessions();
  render();
  if (chat.connected) { void refreshFiles(); return; }
  if (chat.phase === 'starting' || !token) return;
  chat.phase = 'starting';
  chat.status = '正在连接运行时';
  render();
  try {
    const state = await action(chat, 'connect', { resume: chat.session });
    if (state.reset || state.runtime !== chat.runtime) chat.cursor = 0;
    chat.runtime = state.runtime;
    chat.phase = state.phase;
    chat.provider = state.provider;
    chat.mode = state.mode;
    chat.approval = state.approval;
    chat.approvalId = state.approvalId;
    if (state.session) chat.session = state.session;
    if (state.specId) chat.specId = state.specId;
    if (chat.phase === 'ready') chat.status = '等待输入';
    if (chat.phase === 'busy') chat.status = '正在处理任务';
    if (chat.phase === 'approval') {
      chat.status = '等待批准';
    }
    chat.connected = true;
    if (active === chat.id) {
      render();
      void refreshFiles();
    }
    if (chat.specId) void projectApi('/api/specs', { spec: chat.specId }, chat).then(spec => {
      chat.specTasks = spec.tasks;
      if (active === chat.id) render();
    }).catch(() => {});
  }
  catch (error) { chat.connected = false; chat.phase = 'offline'; chat.status = error.message; render(); }
}

function newChat() {
  const chat = { id: crypto.randomUUID(), title: '新项目', messages: [], events: [], phase: 'offline' };
  chats.unshift(chat);
  saveHistory();
  void selectChat(chat);
  byId('prompt').focus();
}

async function closeChat(chat) {
  if (chat.connected) {
    try { await action(chat, 'close'); }
    catch (error) { chat.status = error.message; render(); return; }
  }
  chat.connected = false;
  chat.phase = 'offline';
  chat.status = '项目已保存，选择项目可继续。';
  if (!chat.messages.length && chat.title === '新项目') chats.splice(chats.indexOf(chat), 1);
  if (chat.id === active) {
    const next = chats.find(item => item.id !== chat.id);
    if (next) void selectChat(next);
    else newChat();
  }
  saveHistory();
  renderSessions();
}

function receive(chat, event) {
  chat.cursor = event.seq;
  const notice = (text, ok) => {
    if (text?.trim()) chat.events.push({ text, ok });
    chat.events = chat.events.slice(-100);
  };
  const step = text => { chat.turnEvents = [...(chat.turnEvents ?? []), text].slice(-40); };
  switch (event.kind) {
    case 'ready':
      if (chat.draftPending && chat.projectDraftAnswer) {
        archiveReply(chat, chat.projectDraftAnswer);
      }
      if (chat.turnOutcome && chat.turnOutcome !== 'completed' && chat.turnEvents?.length) {
        archiveReply(chat, chat.turnError || specStatuses[chat.turnOutcome] || chat.turnOutcome);
      }
      chat.turnOutcome = '';
      chat.turnError = '';
      if (Array.isArray(event.checklist)) chat.checklist = event.checklist;
      chat.draftPending = false;
      chat.projectDraftAnswer = '';
      chat.draft = '';
      chat.phase = 'ready';
      chat.status = '等待输入';
      chat.provider = event.provider;
      chat.mode = event.mode;
      if (event.session) chat.session = event.session;
      if (chat.id === active) void refreshFiles();
      break;
    case 'phase':
      chat.draft = '';
      chat.status = event.phase === 'repair' ? '正在恢复工具请求' :
        event.phase === 'finalize' ? '已有成功验证回执，正在收尾' :
        event.phase === 'verify' ? '准备验证当前规格任务' :
        event.phase === 'compact' ? '压缩上下文并恢复任务' : chat.draftPending ? '正在生成项目规格' :
        event.phase === 'retry' ? '调整执行步骤' : event.step > 1 ? '处理工具结果' : '理解任务';
      step(`第 ${event.step} 步 · ${chat.status}`);
      break;
    case 'checklist':
      if (Array.isArray(event.tasks)) chat.checklist = event.tasks;
      break;
    case 'history':
      if (!chat.messages.length && Array.isArray(event.messages)) chat.messages = event.messages;
      break;
    case 'spec_progress':
      if (Array.isArray(event.tasks)) chat.specTasks = event.tasks;
      break;
    case 'turn_status':
      chat.turnOutcome = event.status;
      break;
    case 'turn_error':
      chat.turnError = event.text;
      notice(event.text, false);
      break;
    case 'delta':
      if (chat.phase === 'busy') {
        chat.draft = ((chat.draft || '') + event.text).slice(0, 30000);
        chat.status = '正在生成回复';
      }
      break;
    case 'tool':
      chat.draft = '';
      chat.status = '正在执行 ' + event.text;
      step(chat.status);
      break;
    case 'tool_result': {
      const commandExited = Number.isInteger(event.exitCode);
      const location = typeof event.path === 'string' ? ' · ' + event.path +
        (Number.isInteger(event.line) ? ':' + event.line : '') : '';
      const label = event.text + location + ' · ' + (commandExited ?
        `退出码 ${event.exitCode}` : outcomes[event.outcome] || event.outcome);
      notice(label, event.outcome === 'completed' && (!commandExited || event.exitCode === 0));
      step(label);
      chat.status = '等待模型处理结果';
      if (event.outcome === 'completed' && chat.id === active &&
        ['create_file', 'edit_file', 'edit_files', 'run_command'].includes(event.text)) void refreshFiles();
      break;
    }
    case 'approval':
      chat.phase = 'approval';
      chat.status = '等待批准';
      chat.approval = event.text;
      chat.approvalId = event.approvalId;
      step('等待操作审批');
      break;
    case 'approval_sent':
      chat.phase = 'busy';
      chat.approval = '';
      chat.approvalId = undefined;
      chat.status = event.allowed ? '已批准，等待工具结果' : '已拒绝，等待任务收尾';
      step(chat.status);
      break;
    case 'answer':
      chat.draft = '';
      if (chat.draftPending) {
        chat.projectDraftAnswer = event.text.trim();
        const parts = event.text.split(/^\s*<!-- mercury:(requirements|design|tasks|end) -->\s*$/m);
        const draft = Object.fromEntries(parts.slice(1).flatMap((part, index, all) =>
          index % 2 === 0 && specDocuments.includes(part) ? [[part, all[index + 1].trim()]] : [],
        ));
        if (specDocuments.every(name => draft[name])) chat.specDraft = draft;
        else notice('草稿没有三段规格标记，可将内容手动粘贴到规格管理。');
      } else archiveReply(chat, event.text.trim());
      break;
    case 'spec_drafting':
      chat.draftPending = true;
      chat.status = '正在生成项目规格';
      step(chat.status);
      break;
    case 'spec_created':
      chat.specId = event.spec;
      chat.draftPending = false;
      chat.projectDraftAnswer = '';
      archiveReply(chat, event.text +
        (event.queued ? '\n已排队，接下来自动执行开发任务。' : '\n可从资源管理器打开文档。'));
      expanded.add('specs');
      expanded.add('specs/' + event.spec);
      if (chat.id === active) void refreshFiles();
      break;
    case 'spec_task':
      chat.draft = '';
      chat.turnEvents = [];
      chat.phase = 'busy';
      chat.status = '执行规格任务';
      chat.messages.push({ role: 'user', text: `规格 ${event.spec} · ${event.text}` });
      notice('开始任务：' + event.text);
      break;
    case 'cancelled':
      chat.draft = '';
      notice('当前任务已停止。');
      step('当前任务已停止');
      break;
    case 'notice':
      notice(event.text);
      break;
    case 'closed':
      chat.draft = '';
      chat.connected = false;
      chat.phase = 'offline';
      chat.status = '运行时已退出，点击会话可重连。';
      break;
  }
}

async function poll() {
  await Promise.all(chats.filter(chat => chat.connected).map(async chat => {
    try {
      const { events, runtime, state } = await api(
        `/api/events?id=${chat.id}&after=${chat.cursor}&runtime=${chat.runtime ?? 'unknown'}`,
      );
      if (runtime && runtime !== chat.runtime) {
        chat.runtime = runtime;
        chat.cursor = 0;
        chat.draft = '';
        chat.turnEvents = [];
      }
      for (const event of events) receive(chat, event);
      const previous = chat.phase;
      const previousStatus = chat.status;
      const previousApproval = chat.approval;
      if (state?.phase === 'approval') {
        chat.phase = 'approval';
        chat.status = '等待操作审批';
        chat.approval = state.approval;
        chat.approvalId = state.approvalId;
      } else if (state && previous !== state.phase) {
        chat.phase = state.phase;
        chat.approval = '';
        chat.approvalId = undefined;
        if (state.phase === 'ready') chat.status = '等待输入';
        if (state.phase === 'offline' || state.phase === 'closed') {
          chat.connected = false;
          chat.status = '运行时已断开，点击会话可重连。';
        }
      }
      if (state?.phase === 'busy' && ['正在处理任务', '执行规格任务', '正在提交审批'].includes(chat.status)) {
        const activity = state.activity;
        chat.status = activity?.kind === 'tool' ? `正在执行 ${activity.text}` :
          activity?.kind === 'tool_result' ? `等待模型处理 ${activity.text} 的结果` :
          activity?.kind === 'phase' && activity.phase === 'repair' ? '正在恢复工具请求' :
          activity?.kind === 'phase' && activity.phase === 'finalize' ? '已有成功验证回执，正在收尾' :
          activity?.kind === 'phase' && activity.phase === 'verify' ? '准备验证当前规格任务' :
          activity?.kind === 'phase' ? `等待模型回复 · 第 ${activity.step} 步` :
          activity?.kind === 'approval_sent' ? (activity.allowed ? '已批准，等待工具结果' : '已拒绝，等待任务收尾') :
          '等待模型回复';
      }
      if (events.length || previous !== chat.phase || previousStatus !== chat.status || previousApproval !== chat.approval) {
        saveHistory();
        if (chat.id === active) render();
      }
    } catch (error) {
      chat.connected = false;
      chat.phase = 'offline';
      chat.status = error.message;
      if (chat.id === active) render();
    }
  }));
  if (byId('spec-dialog').open && selectedSpec && !specDirty && Date.now() - lastSpecPoll > 1000) {
    lastSpecPoll = Date.now();
    const id = selectedSpec.id;
    try {
      const data = await projectApi('/api/specs', { spec: id });
      if (selectedSpec?.id === id && !specDirty) {
        if (data.revision !== selectedSpec.revision) showSpec(data);
        else { selectedSpec = data; renderSpecTasks(); }
      }
    } catch {}
  }
  setTimeout(poll, chats.some(chat => chat.phase === 'busy') ? 140 : 360);
}

function showPanel(show) {
  shell.classList.toggle('no-panel', !show);
  byId('toggle-panel').setAttribute('aria-expanded', String(show));
}

function sidebarWidth(side, amount) {
  const min = side === 'left' ? 140 : 250;
  const max = Math.max(min, window.innerWidth * (side === 'left' ? .24 : .40));
  const width = Math.round(Math.max(min, Math.min(max, amount)));
  shell.style.setProperty(`--${side}-width`, width + 'px');
  for (const splitter of document.querySelectorAll(`[data-resize="${side}"]`)) {
    splitter.setAttribute('aria-valuenow', String(width));
    splitter.setAttribute('aria-valuemin', String(min));
    splitter.setAttribute('aria-valuemax', String(Math.round(max)));
  }
  try { localStorage.setItem('mercury-' + side + '-width', String(width)); } catch {}
}

for (const splitter of document.querySelectorAll('[data-resize]')) {
  const side = splitter.dataset.resize;
  const target = () => splitter.parentElement.getBoundingClientRect().width;
  let drag;
  splitter.onpointerdown = event => {
    if (event.button !== 0) return;
    drag = { x: event.clientX, width: target() };
    splitter.setPointerCapture(event.pointerId);
    shell.classList.add('resizing');
  };
  splitter.onpointermove = event => {
    if (drag) sidebarWidth(side, drag.width + (event.clientX - drag.x) * (side === 'left' ? 1 : -1));
  };
  splitter.onlostpointercapture = () => { drag = null; shell.classList.remove('resizing'); };
  splitter.onkeydown = event => {
    if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
    event.preventDefault();
    const shift = event.key === 'ArrowRight' ? 16 : -16;
    sidebarWidth(side, target() + shift * (side === 'left' ? 1 : -1));
  };
}
for (const side of ['left', 'right']) {
  try {
    const width = Number(localStorage.getItem('mercury-' + side + '-width'));
    if (width > 0 && window.innerWidth > 740) sidebarWidth(side, width);
  } catch {}
}

function renderTree() {
  const query = byId('file-search').value.trim().toLowerCase();
  const root = { folders: new Map(), files: [] };
  for (const path of projectPaths) {
    if (query && !path.toLowerCase().includes(query)) continue;
    const parts = path.split('/');
    let node = root;
    for (const folder of parts.slice(0, -1)) {
      if (!node.folders.has(folder)) node.folders.set(folder, { folders: new Map(), files: [] });
      node = node.folders.get(folder);
    }
    node.files.push(path);
  }
  const tree = (node, base) => {
    const group = element('div');
    for (const [name, child] of [...node.folders].sort(([first], [second]) => first.localeCompare(second))) {
      const path = base ? base + '/' + name : name;
      const details = element('details');
      details.open = Boolean(query) || expanded.has(path);
      details.ontoggle = () => {
        if (!query) {
          if (details.open) expanded.add(path);
          else expanded.delete(path);
        }
      };
      details.append(element('summary', name), tree(child, path));
      group.append(details);
    }
    for (const path of node.files) {
      const button = element('button', path.split('/').at(-1), path === openedSource ? 'active' : '');
      button.type = 'button';
      button.title = path;
      button.onclick = () => void openSource(path);
      group.append(button);
    }
    return group;
  };
  if (!root.folders.size && !root.files.length) {
    byId('file-tree').replaceChildren(element('p', query ? '没有匹配的文件。' : '项目还没有生成文件。'));
  } else byId('file-tree').replaceChildren(tree(root, ''));
}

async function refreshFiles() {
  const chat = current();
  if (!token || !chat?.connected) return;
  try {
    const project = await projectApi('/api/project', {}, chat);
    if (active !== chat.id) return;
    projectPaths = project.paths;
    renderTree();
  } catch (error) {
    if (active !== chat.id) return;
    byId('file-tree').textContent = error.message === '会话 ID 无效。' ?
      '当前服务版本不支持项目文件，请打开新版工作台。' : error.message;
  }
}

const syntax = /("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\/\/.*|#.*|\b(?:function|const|let|return|if|else|async|await|class|new|import|export|from|def|with|try|except|raise|for|while|lambda|yield|None|True|False)\b|\b\d+(?:\.\d+)?\b)/g;

function renderCode(text) {
  const source = byId('source');
  const lines = text.split(/\r?\n/);
  sourceLines = lines.slice(0, 2500);
  selectedLine = 1;
  const fragment = document.createDocumentFragment();
  sourceLines.forEach((line, index) => {
    const row = element('div', undefined, 'code-row');
    row.dataset.line = String(index + 1);
    row.onclick = () => selectLine(index + 1);
    row.append(element('span', String(index + 1), 'line-number'));
    const code = element('code');
    line.split(syntax).forEach((part, i) => {
      if (i % 2 === 0) code.append(part);
      else {
        const type = /^[#\/]/.test(part) ? 'comment' : /^["']/.test(part) ? 'string' :
          /^\d/.test(part) ? 'number' : 'key';
        code.append(element('span', part, 'syntax-' + type));
      }
    });
    row.append(code);
    fragment.append(row);
  });
  source.replaceChildren(fragment);
  source.scrollTop = 0;
  source.dataset.truncated = String(lines.length > 2500);
  byId('find-source').disabled = false;
  byId('minimap').hidden = false;
  selectLine(1);
  updateMatches(false);
  const canvas = byId('minimap').querySelector('canvas');
  const map = canvas.getContext('2d');
  map.clearRect(0, 0, canvas.width, canvas.height);
  const scale = canvas.height / Math.max(sourceLines.length, 1);
  sourceLines.forEach((line, index) => {
    if (!line.trim()) return;
    const indent = line.length - line.trimStart().length;
    map.fillStyle = /^\s*(?:#|\/\/)/.test(line) ? '#5d6075' : '#aa8d7a';
    map.fillRect(Math.min(indent * .6, 18), index * scale, Math.min(line.trim().length * .48, 27), Math.max(.5, scale * .38));
  });
}

function selectLine(line, scroll = false) {
  if (!sourceLines.length) return;
  const source = byId('source');
  source.querySelector('.selected')?.classList.remove('selected');
  selectedLine = Math.max(1, Math.min(sourceLines.length, line));
  const row = source.children[selectedLine - 1];
  row?.classList.add('selected');
  if (scroll) row?.scrollIntoView({ block: 'nearest' });
  const count = source.dataset.truncated === 'true' ? '显示前 2500 行' : `${sourceLines.length} 行`;
  byId('source-status').textContent = `行 ${selectedLine} · ${count} · 只读`;
}

function updateMatches(scroll = true) {
  const source = byId('source');
  source.querySelectorAll('.match,.active-match').forEach(node => node.classList.remove('match', 'active-match'));
  const query = byId('code-find').hidden ? '' : byId('code-query').value.toLowerCase();
  matches = query ? sourceLines.flatMap((line, index) => line.toLowerCase().includes(query) ? [index] : []) : [];
  matchIndex = 0;
  for (const index of matches) source.children[index]?.classList.add('match');
  selectMatch(0, scroll);
}

function selectMatch(delta, scroll = true) {
  const source = byId('source');
  source.querySelector('.active-match')?.classList.remove('active-match');
  if (matches.length) {
    matchIndex = (matchIndex + delta + matches.length) % matches.length;
    const line = matches[matchIndex];
    source.children[line]?.classList.add('active-match');
    if (scroll) selectLine(line + 1, true);
  }
  byId('code-matches').textContent = matches.length ? `${matchIndex + 1}/${matches.length}` :
    byId('code-query').value ? '无匹配' : '';
}

function showCodeFind(show) {
  if (show && byId('find-source').disabled) return;
  byId('code-find').hidden = !show;
  updateMatches(show);
  if (show) { byId('code-query').focus(); byId('code-query').select(); }
  else byId('source').focus();
}

byId('find-source').onclick = () => showCodeFind(true);
byId('code-query').oninput = () => updateMatches();
byId('code-query').onkeydown = event => {
  if (event.key === 'Enter') { event.preventDefault(); selectMatch(event.shiftKey ? -1 : 1); }
  if (event.key === 'Escape') showCodeFind(false);
};
byId('code-prev').onclick = () => selectMatch(-1);
byId('code-next').onclick = () => selectMatch(1);
byId('code-close').onclick = () => showCodeFind(false);
byId('minimap').onclick = event => {
  const rect = byId('minimap').getBoundingClientRect();
  if (event.detail) selectLine(1 + Math.floor((event.clientY - rect.top) / rect.height * sourceLines.length), true);
  byId('source').focus();
};
byId('source').onkeydown = event => {
  const movement = { ArrowUp: -1, ArrowDown: 1 }[event.key];
  if (movement && sourceLines.length) { event.preventDefault(); selectLine(selectedLine + movement, true); }
};
byId('editor').addEventListener('keydown', event => {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'f') {
    event.preventDefault();
    showCodeFind(true);
  }
});

function renderTabs() {
  byId('editor-tabs').replaceChildren(...[...tabs.keys()].map(path => {
    const tab = element('div', undefined, 'editor-tab' + (path === openedSource ? ' active' : ''));
    const select = element('button', path.split('/').at(-1));
    select.type = 'button';
    select.title = path;
    select.onclick = () => void openSource(path);
    const close = element('button', '×');
    close.type = 'button';
    close.setAttribute('aria-label', '关闭文件 ' + path);
    close.onclick = () => {
      tabs.delete(path);
      if (openedSource !== path) return renderTabs();
      openedSource = '';
      const next = [...tabs.keys()].at(-1);
      if (next) void openSource(next);
      else {
        codeRequest++;
        sourceLines = [];
        renderTabs();
        renderTree();
        byId('source-path').textContent = '代码预览';
        byId('source').hidden = true;
        byId('project-home').hidden = false;
        byId('source-status').textContent = '只读预览';
        byId('add-context').disabled = byId('refresh-source').disabled = true;
        byId('find-source').disabled = true;
        byId('code-find').hidden = byId('minimap').hidden = true;
      }
    };
    tab.append(select, close);
    return tab;
  }));
}

async function openSource(path) {
  if (!projectMode) switchView(true);
  const request = ++codeRequest;
  openedSource = path;
  tabs.set(path, true);
  renderTabs();
  renderTree();
  byId('source-path').textContent = path;
  byId('project-home').hidden = true;
  byId('source').hidden = false;
  byId('source').textContent = '正在读取…';
  sourceLines = [];
  byId('find-source').disabled = true;
  byId('minimap').hidden = true;
  byId('add-context').disabled = true;
  byId('refresh-source').disabled = false;
  try {
    const data = await projectApi('/api/source', { path });
    if (request !== codeRequest) return;
    renderCode(data.text);
    byId('add-context').disabled = false;
  } catch (error) {
    if (request === codeRequest) byId('source').textContent = error.message;
  }
}

function switchView(project) {
  if (projectMode === project) return;
  projectMode = project;
  shell.classList.toggle('project-mode', project);
  byId('toggle-view').setAttribute('aria-pressed', String(project));
  byId('editor').hidden = !project;
  showPanel(!project && !window.matchMedia('(max-width:740px)').matches);
  if (project) void refreshFiles();
  render();
  try { localStorage.setItem('mercury-desktop-view', project ? 'project' : 'chat'); } catch {}
}

function renderAttachment() {
  byId('source-context').hidden = !attachedPath;
  byId('attached-path').textContent = attachedPath;
}

byId('toggle-view').onclick = () => switchView(!projectMode);
byId('focus-agent').onclick = () => byId('prompt').focus();
byId('show-chats').onclick = () => { renderSessions(); byId('chat-dialog').showModal(); };
byId('close-chats').onclick = () => byId('chat-dialog').close();
byId('refresh-files').onclick = () => void refreshFiles();
byId('file-search').oninput = renderTree;
byId('refresh-source').onclick = () => { if (openedSource) void openSource(openedSource); };
byId('add-context').onclick = () => {
  attachedPath = openedSource;
  renderAttachment();
  byId('prompt').focus();
};
byId('remove-context').onclick = () => { attachedPath = ''; renderAttachment(); };
const specStatus = text => { byId('spec-status').textContent = text; };
const specInput = name => byId('spec-' + name);

function renderSpecTasks() {
  const chat = current();
  const tasks = selectedSpec?.tasks ?? [];
  const runnable = task => ['pending', 'incomplete', 'failed', 'blocked', 'cancelled', 'interrupted'].includes(task.status);
  const running = tasks.some(task => ['queued', 'running'].includes(task.status));
  const canRun = !specDirty && chat?.phase === 'ready' && chat.mode === 'act' && !running;
  const next = tasks.some(runnable);
  const button = byId('run-spec');
  const activeTask = tasks.find(task => task.status === 'running');
  button.disabled = !canRun || !next;
  button.textContent = running ? '队列执行中' : tasks.length && !next ? '任务已全部完成' : '顺序执行待办';
  byId('spec-run-state').textContent = activeTask ?
    `${chat?.phase === 'approval' ? '等待操作审批' : '当前任务'} · ${activeTask.title}` :
    running ? '待办已排队。' : specDirty ? '请先保存规格。' :
    next && !canRun ? '工作台正在连接或处理其他请求。' : '';
  byId('save-spec').disabled = running;
  byId('spec-task-list').replaceChildren(...tasks.map(task => {
    const row = element('div', undefined, 'spec-task');
    row.append(element('span', task.title), element('small', specStatuses[task.status] || task.status));
    if (runnable(task)) {
      const control = element('button', '执行');
      control.type = 'button';
      control.disabled = !canRun;
      control.onclick = () => runSpec(task.id);
      row.append(control);
    }
    return row;
  }));
}

function showSpec(data) {
  selectedSpec = data;
  specDirty = false;
  byId('spec-id').value = data?.id ?? '';
  byId('spec-id').readOnly = Boolean(data);
  for (const name of specDocuments) specInput(name).value = data?.docs[name] ?? '';
  byId('spec-list').value = data?.id ?? '';
  renderSpecTasks();
}

async function loadSpecs(id = '') {
  const { ids } = await projectApi('/api/specs');
  byId('spec-list').replaceChildren(new Option('新建规格', ''), ...ids.map(item => new Option(item, item)));
  showSpec(id ? await projectApi('/api/specs', { spec: id }) : null);
}

async function runSpec(task) {
  const chat = current();
  if (specDirty || !selectedSpec) return;
  try {
    await action(chat, 'run-spec', { spec: selectedSpec.id, task });
    chat.phase = 'busy';
    chat.status = '执行规格任务';
    byId('spec-dialog').close();
    render();
  } catch (error) { specStatus(error.message); }
}

byId('open-specs').onclick = async () => {
  byId('spec-dialog').showModal();
  byId('load-draft').disabled = !current()?.specDraft;
  specStatus('');
  try { if (!specDirty) await loadSpecs(current()?.specId ?? selectedSpec?.id); }
  catch (error) { specStatus(error.message); }
};
byId('close-specs').onclick = () => byId('spec-dialog').close();
byId('spec-list').onchange = async event => {
  if (specDirty) {
    event.target.value = selectedSpec?.id ?? '';
    specStatus('先保存当前草稿，再切换规格。');
    return;
  }
  try { await loadSpecs(event.target.value); specStatus(''); }
  catch (error) { specStatus(error.message); }
};
for (const name of specDocuments) specInput(name).oninput = () => {
  specDirty = true;
  renderSpecTasks();
};
byId('load-draft').onclick = () => {
  const draft = current()?.specDraft;
  if (!draft) return;
  for (const name of specDocuments) specInput(name).value = draft[name];
  specDirty = true;
  renderSpecTasks();
  specStatus('草稿已载入，保存前可编辑。');
};
byId('save-spec').onclick = async () => {
  const chat = current();
  const spec = byId('spec-id').value.trim();
  try {
    await action(chat, 'save-spec', {
      spec, revision: selectedSpec?.revision,
      docs: Object.fromEntries(specDocuments.map(name => [name, specInput(name).value])),
    });
    await loadSpecs(spec);
    specStatus(`已保存到 specs/${spec}/`);
    if (projectMode) void refreshFiles();
  } catch (error) { specStatus(error.message); }
};
byId('run-spec').onclick = () => void runSpec();

byId('toggle-panel').onclick = () => showPanel(shell.classList.contains('no-panel'));
byId('toggle-sidebar').onclick = () => shell.classList.toggle('no-sidebar');
byId('new-chat').onclick = () => { byId('chat-dialog').close(); newChat(); };
byId('search').oninput = renderSessions;
byId('compare').onchange = event => { comparisonId = event.target.value; render(); };
byId('prompt').oninput = () => { byId('send').disabled = current()?.phase !== 'ready' || !byId('prompt').value.trim(); };
byId('prompt').onkeydown = event => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    byId('compose').requestSubmit();
  }
};
document.addEventListener('keydown', event => {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
    event.preventDefault();
    newChat();
  }
});
document.querySelectorAll('[data-prompt]').forEach(button => button.onclick = () => {
  byId('prompt').value = button.dataset.prompt;
  byId('prompt').oninput();
  byId('prompt').focus();
});

byId('compose').onsubmit = async event => {
  event.preventDefault();
  const chat = current();
  const prompt = byId('prompt');
  const text = prompt.value.trim();
  if (!text || chat?.phase !== 'ready') return;
  const message = [
    attachedPath ? '相关文件路径（工作区相对路径）：' + attachedPath : '',
    text,
  ].filter(Boolean).join('\n\n');
  chat.phase = 'busy';
  chat.draft = '';
  chat.turnEvents = [];
  const autoSpec = projectMode && !chat.specId && !text.startsWith('/');
  chat.draftPending = autoSpec;
  chat.status = '正在处理任务';
  chat.messages.push({ role: 'user', text: attachedPath ? text + '\n\n@' + attachedPath : text });
  if (chat.title === '新项目') chat.title = text.replace(/\s+/g, ' ').slice(0, 32);
  prompt.value = '';
  saveHistory();
  renderSessions();
  render();
  byId('conversation').scrollTop = byId('conversation').scrollHeight;
  try { await action(chat, 'send', { text: message, label: text, autoSpec }); }
  catch (error) {
    chat.draftPending = false;
    chat.status = error.message;
    chat.phase = 'ready';
    if (active === chat.id) { prompt.value = text; render(); }
  }
};

async function control(name, data) {
  const chat = current();
  if (!chat) return;
  const before = chat.phase;
  const approvalId = chat.approvalId;
  chat.phase = 'busy';
  chat.status = name === 'stop' ? '正在停止' : '正在提交审批';
  render();
  try {
    await action(chat, name, name === 'approve' ? { ...data, approvalId } : data);
    if (name === 'approve' && chat.phase === 'busy' && chat.status === '正在提交审批') {
      chat.status = data.allow ? '已批准，等待工具结果' : '已拒绝，等待任务收尾';
    }
  }
  catch (error) { chat.phase = before; chat.status = error.message; }
  if (active === chat.id) render();
}
byId('approve').onclick = () => void control('approve', { allow: true });
byId('deny').onclick = () => void control('approve', { allow: false });
byId('stop').onclick = () => void control('stop');

fetch('/api/config').then(response => response.json()).then(async config => {
  token = config.token;
  try {
    const { projects } = await api('/api/projects');
    const existing = new Set(chats.map(chat => chat.id));
    for (const project of projects) {
      if (!existing.has(project.id)) chats.push({
        ...project, events: [], messages: [], cursor: 0, phase: 'offline', connected: false,
      });
    }
  } catch {}
  if (window.matchMedia('(max-width:740px)').matches) {
    shell.classList.add('no-sidebar');
    showPanel(false);
  }
  if (chats.length) void selectChat(chats[0]);
  else newChat();
  try { if (localStorage.getItem('mercury-desktop-view') !== 'chat') switchView(true); else void refreshFiles(); }
  catch { switchView(true); }
  void poll();
}).catch(() => {
  byId('status').textContent = '无法连接本地工作台。';
  byId('connection-status').hidden = false;
  byId('connection-status').textContent = '无法连接本地工作台，请重新启动服务。';
});
