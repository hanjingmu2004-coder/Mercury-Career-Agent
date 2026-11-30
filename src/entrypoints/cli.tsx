import { parseArgs } from 'node:util';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { homedir } from 'node:os';
import { join, resolve } from 'node:path';
import { QueryEngine } from '../QueryEngine.js';
import { resolveWorkspace } from '../bootstrap/workspace.js';
import { TurnHistory } from '../history.js';
import { UsageTracker } from '../cost-tracker.js';
import { Tasks } from '../tasks.js';
import { safeText } from '../ink/safe-text.js';
import { createModel } from '../services/model.js';
import { settingsFromEnv } from '../setup.js';
import { ToolRegistry } from '../tools.js';
import { createFileReadTool } from '../tools/FileReadTool/index.js';
import { createListFilesTool } from '../tools/ListFilesTool/index.js';
import { createGlobTool } from '../tools/GlobTool/index.js';
import { createGrepTool } from '../tools/GrepTool/index.js';
import { createTaskCreateTool } from '../tools/TaskCreateTool/index.js';
import { createTaskGetTool } from '../tools/TaskGetTool/index.js';
import { createTaskListTool } from '../tools/TaskListTool/index.js';
import { createTaskUpdateTool } from '../tools/TaskUpdateTool/index.js';

function enableColor() {
  // Ink's color library reads terminal settings when it is first imported.
  delete process.env.NO_COLOR;
  process.env.FORCE_COLOR = '3';
}

const launcher = fileURLToPath(new URL('../../scripts/mercury.js', import.meta.url));

async function runCoding(args: string[]) {
  const child = spawn(process.execPath, [launcher, '--act', ...args], { stdio: 'inherit' });
  // The shared terminal delivers Ctrl+C to the launcher and its Python child.
  const keepParentAlive = () => {};
  process.on('SIGINT', keepParentAlive);
  try {
    process.exitCode = await new Promise<number>((resolve, reject) => {
      child.once('error', reject);
      child.once('exit', (code, signal) => resolve(code ?? (signal === 'SIGINT' ? 130 : 1)));
    });
  } finally {
    process.removeListener('SIGINT', keepParentAlive);
  }
}

async function openCoding(args: string[]) {
  const informationOnly = args.some(arg => ['--help', '-h', '--sessions', '--list-skills', '--export-session']
    .includes(arg.split('=')[0]));
  if (process.stdin.isTTY && process.stdout.isTTY && !informationOnly) {
    const [{ render }, { App }] = await Promise.all([
      import('ink'), import('../ink/App.js'),
    ]);
    const start = () => spawn(process.execPath, [launcher, '--act', '--ink', ...args], {
      stdio: 'pipe', env: { ...process.env, PYTHONUNBUFFERED: '1', PYTHONIOENCODING: 'utf-8' },
    });
    const app = render(<App coding={start} />, { exitOnCtrlC: false });
    await app.waitUntilExit();
    return;
  }
  await runCoding(args);
}

async function main() {
  const args = process.argv.slice(2);
  if (args[0] === '--act') {
    const codingArgs = args.slice(1);
    if (codingArgs[0] === '--color') {
      enableColor();
      codingArgs.shift();
    }
    await openCoding(codingArgs);
    return;
  }
  const { values, positionals } = parseArgs({
    options: {
      workspace: { type: 'string' },
      plan: { type: 'boolean' },
      'save-session': { type: 'boolean' },
      resume: { type: 'string' },
      help: { type: 'boolean', short: 'h' },
      color: { type: 'boolean' },
    },
    allowPositionals: true,
  });
  if (values.help) {
    console.log('Mercury\nPlan: npm run start:ts -- [--workspace PATH] [--plan] [--color] [--save-session | --resume ID] [task]\nCode: npm run start:ts -- --act [--color] [coding options] [task]\nRun with --act --help for coding options.');
    return;
  }
  if (positionals.length > 1) throw new Error('Pass the task as one quoted argument.');
  if (values.resume && values['save-session']) throw new Error('Choose --save-session or --resume.');
  const workspace = await resolveWorkspace(values.workspace ?? process.env.INIT_CWD ?? process.cwd());
  const settings = settingsFromEnv(process.env);
  const tasks = new Tasks();
  const history = values.resume || values['save-session'] ? await TurnHistory.open(
    resolve(process.env.MERCURY_TS_SESSION_DIR ?? join(homedir(), '.mercury', 'ts-sessions')),
    workspace, values.resume,
  ) : new TurnHistory();
  if (history.id) console.error('Session ID: ' + history.id);
  const usage = new UsageTracker();
  const tools = new ToolRegistry(new Map([
    ['list_files', createListFilesTool(workspace)],
    ['read_file', createFileReadTool(workspace)],
    ['glob', createGlobTool(workspace)],
    ['grep', createGrepTool(workspace)],
    ['task_create', createTaskCreateTool(tasks)],
    ['task_get', createTaskGetTool(tasks)],
    ['task_list', createTaskListTool(tasks)],
    ['task_update', createTaskUpdateTool(tasks)],
  ]));
  const engine = new QueryEngine(createModel(settings, usage), tools, settings.budget, history);
  if (positionals.length) {
    const controller = new AbortController();
    const abort = () => controller.abort();
    process.once('SIGINT', abort);
    try {
      console.log(safeText(await engine.submit(positionals[0], controller.signal)));
    } catch (error) {
      if (!controller.signal.aborted) throw error;
      process.exitCode = 130;
    } finally {
      process.removeListener('SIGINT', abort);
    }
  } else {
    if (!process.stdin.isTTY) throw new Error('Pass a task when running without an interactive terminal.');
    if (values.color) enableColor();
    const [{ render }, { App }] = await Promise.all([import('ink'), import('../ink/App.js')]);
    let codingRequested = false;
    const app = render(<App engine={engine} usage={usage} onAct={() => { codingRequested = true; }} />,
      { exitOnCtrlC: false });
    await app.waitUntilExit();
    if (codingRequested) {
      await openCoding(['--workspace', workspace]);
    }
  }
}

try {
  await main();
} catch (error) {
  console.error(safeText(error instanceof Error ? error.message : 'Mercury TypeScript preview failed.'));
  process.exitCode = 1;
}
