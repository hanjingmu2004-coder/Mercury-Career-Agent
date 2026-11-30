const { spawn, spawnSync } = require('node:child_process');
const path = require('node:path');

const root = path.resolve(__dirname, '..');
const windows = process.platform === 'win32';
const candidates = [
  process.env.MERCURY_PYTHON,
  path.join(root, '.venv', windows ? 'Scripts' : 'bin', windows ? 'python.exe' : 'python'),
  'python',
  'python3',
  ...(windows ? ['py'] : []),
].filter(Boolean);

const cliArgs = process.argv.slice(2);
const testing = cliArgs[0] === '--test';
const probe = testing ? 'import pytest, httpx, pydantic' : 'import httpx, pydantic';
const python = candidates.find(
  candidate => spawnSync(candidate, ['-c', probe], { stdio: 'ignore' }).status === 0
);

if (!python) {
  const requirements = testing ? 'requirements-dev.txt' : 'requirements.txt';
  console.error(`Install Python dependencies with python -m pip install -r ${requirements}.`);
  process.exit(1);
}

const args = testing
  ? ['-m', 'pytest', ...cliArgs.slice(1)]
  : ['-m', 'mercury', '--workspace', process.env.INIT_CWD || root, ...cliArgs];
const child = spawn(python, args, { stdio: 'inherit', cwd: root });
child.on('error', error => {
  console.error(error.message);
  process.exitCode = 1;
});
child.on('exit', (code, signal) => {
  process.exitCode = code ?? (signal === 'SIGINT' ? 130 : 1);
});

// The terminal sends Ctrl+C to both processes. Forward an explicit termination signal.
process.on('SIGINT', () => {});
process.on('SIGTERM', () => child.kill('SIGTERM'));
