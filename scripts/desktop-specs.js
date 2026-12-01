const fs = require('node:fs');
const { createHash, randomUUID } = require('node:crypto');
const { join } = require('node:path');

const documents = ['requirements', 'design', 'tasks'];
const epoch = randomUUID();
const hash = text => createHash('sha256').update(text).digest('hex');
const slug = /^[a-z0-9][a-z0-9-]{0,47}$/;

function draftDocuments(text) {
  const parts = text.split(/^\s*<!-- mercury:(requirements|design|tasks|end) -->\s*$/m);
  const result = {};
  for (let index = 1; index < parts.length; index += 2) {
    const name = parts[index];
    if (name === 'end') break;
    if (Object.hasOwn(result, name) || !parts[index + 1]?.trim()) {
      throw new Error('规格草稿缺少内容或出现了重复段落。');
    }
    result[name] = parts[index + 1].trim() + '\n';
  }
  if (!documents.every(name => result[name]) || !parts.includes('end')) {
    throw new Error('规格草稿缺少需求、设计或任务段落。');
  }
  return result;
}

function specStore(workspace) {
  const base = join(fs.realpathSync(workspace), 'specs');

  function directory(id, create = false) {
    if (typeof id !== 'string' || !slug.test(id) || /^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])$/.test(id)) {
      throw new Error('规格名必须使用可用的小写字母、数字和短横线。');
    }
    if (create) fs.mkdirSync(base, { recursive: true });
    if (!fs.existsSync(base) || fs.realpathSync(base) !== base) throw new Error('规格目录不可用。');
    const path = join(base, id);
    if (create) fs.mkdirSync(path);
    if (!fs.statSync(path).isDirectory() || fs.realpathSync(path) !== path) throw new Error('规格目录不可用。');
    return path;
  }

  function read(path, fallback) {
    try {
      const stat = fs.lstatSync(path);
      if (!stat.isFile() || stat.size > 64 * 1024) throw new Error('规格文件不可用或超过 64 KB。');
      return fs.readFileSync(path, 'utf8');
    } catch (error) {
      if (error.code === 'ENOENT' && fallback !== undefined) return fallback;
      throw error;
    }
  }

  function write(path, text) {
    const temp = path + '.' + randomUUID() + '.tmp';
    try {
      fs.writeFileSync(temp, text, { flag: 'wx' });
      fs.renameSync(temp, path);
    } finally {
      if (fs.existsSync(temp)) fs.unlinkSync(temp);
    }
  }

  function parse(text) {
    const seen = new Set();
    const tasks = [];
    let fence = '';
    for (const [index, line] of text.split(/\r?\n/).entries()) {
      const marker = /^\s*(`{3,}|~{3,})/.exec(line)?.[1];
      if (marker) {
        if (!fence) fence = marker;
        else if (marker[0] === fence[0] && marker.length >= fence.length) fence = '';
        continue;
      }
      if (fence) continue;
      const match = /^\s*[-*]\s+\[([ xX])\]\s+(.+?)\s*$/.exec(line);
      if (!match) continue;
      const title = match[2];
      if (title.length > 500) throw new Error('任务标题最多 500 字符。');
      const id = hash(title).slice(0, 20);
      if (seen.has(id)) throw new Error('任务标题不能重复。');
      seen.add(id);
      tasks.push({ id, title, line: index, checked: match[1] !== ' ' });
      if (tasks.length > 100) throw new Error('一份规格最多包含 100 项任务。');
    }
    return tasks;
  }

  function get(id) {
    const path = directory(id);
    const docs = Object.fromEntries(documents.map(name => [name, read(join(path, name + '.md'))]));
    const state = JSON.parse(read(join(path, '.run-state.json'), '{}'));
    const tasks = parse(docs.tasks).map(task => {
      const entry = state[task.id];
      const status = !entry || entry.status === 'review' ? 'pending' :
        (['running', 'queued'].includes(entry.status) && entry.epoch !== epoch) ? 'interrupted' : entry.status;
      return { ...task, status: task.checked ? 'done' : status };
    });
    return { id, docs, tasks, revision: hash(JSON.stringify(docs)) };
  }

  function save(id, docs, revision) {
    if (!docs || documents.some(name => typeof docs[name] !== 'string' ||
      Buffer.byteLength(docs[name]) > 60 * 1024)) throw new Error('每份规格文档必须是 60 KB 以内的文本。');
    parse(docs.tasks);
    if (revision !== undefined && get(id).revision !== revision) throw new Error('规格已变更，请刷新后再保存。');
    const path = directory(id, revision === undefined);
    for (const name of documents) write(join(path, name + '.md'), docs[name]);
    return get(id);
  }

  function setStatus(id, ids, status) {
    const path = join(directory(id), '.run-state.json');
    const state = JSON.parse(read(path, '{}'));
    const valid = new Set(get(id).tasks.map(task => task.id));
    const next = Object.fromEntries(Object.entries(state).filter(([key]) => valid.has(key)));
    for (const task of ids) if (valid.has(task)) next[task] = { status, epoch };
    write(path, JSON.stringify(next));
  }

  function complete(id, taskId) {
    const spec = get(id);
    const task = spec.tasks.find(item => item.id === taskId);
    if (task?.status !== 'running') throw new Error('任务已不在执行中。');
    const newline = spec.docs.tasks.includes('\r\n') ? '\r\n' : '\n';
    const lines = spec.docs.tasks.split(/\r?\n/);
    lines[task.line] = lines[task.line].replace(/^(\s*[-*]\s+\[) (\])/, '$1x$2');
    write(join(directory(id), 'tasks.md'), lines.join(newline));
  }

  function list() {
    if (!fs.existsSync(base)) return [];
    if (fs.realpathSync(base) !== base) throw new Error('规格目录不可用。');
    return fs.readdirSync(base, { withFileTypes: true })
      .filter(entry => entry.isDirectory() && slug.test(entry.name) &&
        documents.every(name => fs.existsSync(join(base, entry.name, name + '.md'))))
      .map(entry => entry.name).sort();
  }

  return { list, get, save, setStatus, complete };
}

module.exports = { specStore, draftDocuments };
