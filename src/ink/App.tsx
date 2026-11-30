import { useEffect, useRef, useState } from 'react';
import type { ChildProcessWithoutNullStreams } from 'node:child_process';
import { createInterface } from 'node:readline';
import { Box, Static, Text, useApp, useInput, useStdout, type Key } from 'ink';
import type { QueryEngine, QueryEvent } from '../QueryEngine.js';
import type { UsageTracker } from '../cost-tracker.js';
import { runCommand } from '../commands.js';
import { colors, MercuryBanner } from './MercuryBanner.js';
import { safeText } from './safe-text.js';

const outcomes = {
  completed: 'Completed',
  unknown_tool: 'Unavailable',
  invalid_arguments: 'Invalid arguments',
  scope_denied: 'Access denied',
  execution_error: 'Execution failed',
};
const compactReply = (text: string) => text.replace(/\n(?:[^\S\n]*\n){2,}/g, '\n\n').trim();

type Entry = { kind: 'user' | 'answer' | 'notice' | 'tool'; text: string; ok?: boolean };
const segmenter = new Intl.Segmenter(undefined, { granularity: 'grapheme' });
const characters = (text: string) => Array.from(segmenter.segment(text), part => part.segment);

type Props = { coding: () => ChildProcessWithoutNullStreams } |
  { engine: QueryEngine; usage: UsageTracker; onAct: () => void };

export function App(props: Props) {
  const coding = 'coding' in props ? props.coding : undefined;
  const { exit } = useApp();
  const { stdout } = useStdout();
  const [editor, setEditor] = useState({ parts: [] as string[], cursor: 0 });
  const [log, setLog] = useState<Entry[]>([]);
  const [status, setStatus] = useState(coding ? 'Opening coding session' : '');
  const [approval, setApproval] = useState(false);
  const [mode, setMode] = useState<'plan' | 'act'>(coding ? 'act' : 'plan');
  const [provider, setProvider] = useState('');
  const active = useRef<AbortController | null>(null);
  const backend = useRef<ChildProcessWithoutNullStreams | null>(null);
  const gate = useRef<'busy' | 'ready' | 'approval' | 'closed'>('busy');
  const queued = useRef<string[]>([]);
  const append = (kind: Entry['kind'], text: string, ok?: boolean) => {
    const visible = safeText(text).trimEnd();
    if (visible.trim()) setLog(previous => [...previous, { kind, text: visible, ok }]);
  };

  const takeInput = () => {
    setEditor({ parts: [], cursor: 0 });
    const task = editor.parts.join('').trim();
    return task === './help' ? '/help' : task;
  };

  const editInput = (text: string, key: Key) => {
    setEditor(({ parts, cursor }) => {
      if (key.leftArrow) return { parts, cursor: Math.max(0, cursor - 1) };
      if (key.rightArrow) return { parts, cursor: Math.min(parts.length, cursor + 1) };
      if (key.ctrl && text === 'a') return { parts, cursor: 0 };
      if (key.ctrl && text === 'e') return { parts, cursor: parts.length };
      if (key.backspace && cursor > 0) {
        return { parts: [...parts.slice(0, cursor - 1), ...parts.slice(cursor)], cursor: cursor - 1 };
      }
      if (key.delete && cursor < parts.length) {
        return { parts: [...parts.slice(0, cursor), ...parts.slice(cursor + 1)], cursor };
      }
      if (!text || key.ctrl || key.meta || key.backspace || key.delete) return { parts, cursor };
      const before = parts.slice(0, cursor).join('');
      const after = parts.slice(cursor).join('');
      const inserted = safeText(text).replace(/[\t\n]/g, ' ').slice(0, 4000 - before.length - after.length);
      return { parts: characters(before + inserted + after), cursor: characters(before + inserted).length };
    });
  };

  const sendCoding = (task: string) => {
    gate.current = 'busy';
    setStatus('Working');
    append('user', task);
    backend.current?.stdin.write(task.replace(/[\r\n]/g, ' ') + '\n');
  };

  useEffect(() => {
    if (!coding) return;
    const child = coding();
    backend.current = child;
    const stdout = createInterface({ input: child.stdout });
    const stderr = createInterface({ input: child.stderr });
    const close = (message: string) => {
      if (gate.current === 'closed') return;
      gate.current = 'closed';
      backend.current = null;
      setApproval(false);
      setStatus(message);
    };
    child.stdin.on('error', () => close('Coding session disconnected'));
    child.on('error', error => close(safeText(error.message)));
    child.on('close', code => close(code === 0 ? 'Coding session ended' : `Coding session exited (${code ?? 'interrupted'})`));
    stderr.on('line', line => append('notice', line));
    stdout.on('line', line => {
      if (!line.startsWith('\x1e')) {
        append('notice', line);
        return;
      }
      if (gate.current === 'closed') return;
      let event: { kind: string; text?: string; mode?: string; outcome?: string; provider?: string };
      try {
        event = JSON.parse(line.slice(1));
      } catch {
        append('notice', 'Invalid coding event.');
        return;
      }
      const text = typeof event.text === 'string' ? event.text : '';
      if (event.kind === 'initial_task') {
        setStatus('Working');
        append('user', text);
      } else if (event.kind === 'ready') {
        gate.current = 'ready';
        setMode(event.mode === 'plan' ? 'plan' : 'act');
        setProvider(event.provider === 'ollama' ? 'Ollama local' :
          event.provider === 'deepseek' ? 'DeepSeek' : '');
        setStatus('');
        const next = queued.current.shift();
        if (next) sendCoding(next);
      } else if (event.kind === 'approval') {
        gate.current = 'approval';
        append('notice', text);
        setApproval(true);
      } else if (event.kind === 'tool') {
        setStatus('Processing ' + safeText(text));
      } else if (event.kind === 'tool_result') {
        const ok = event.outcome === 'completed';
        append('tool', `${text}  ·  ${ok ? 'Completed' : (event.outcome ?? 'Unknown').replaceAll('_', ' ')}`, ok);
        setStatus('Waiting for model');
      } else if (event.kind === 'delta') {
        if (text.trim()) setStatus(previous => previous === 'Stopping…' ? previous : 'Writing reply');
      } else if (event.kind === 'answer') {
        append('answer', compactReply(text));
      } else if (event.kind === 'cancelled') {
        setApproval(false);
        append('notice', 'Turn stopped.');
      }
    });
    return () => {
      stdout.close();
      stderr.close();
      child.stdout.resume();
      child.stderr.resume();
      child.stdin.end();
    };
  }, [coding]);

  const observe = (event: QueryEvent) => {
    if (event.phase === 'model') {
      setStatus(event.step === 1 ? 'Waiting for model' : 'Waiting for model to review tool results');
    } else if (event.phase === 'tool') {
      setStatus('Processing ' + safeText(event.name));
    } else {
      append('tool', `${event.name}  ·  ${outcomes[event.outcome]}  ·  ${event.elapsedMs} ms`, event.outcome === 'completed');
    }
  };

  const startPlan = (engine: QueryEngine, task: string) => {
    const controller = new AbortController();
    active.current = controller;
    setStatus('Preparing task');
    append('user', task);
    void engine.submit(task, controller.signal, observe).then(answer => append('answer', compactReply(answer)), error => {
      append('notice', controller.signal.aborted ? 'Turn stopped.' :
        error instanceof Error ? error.message : 'Task failed.');
    }).finally(() => {
      active.current = null;
      setStatus('');
      const next = queued.current.shift();
      if (next) startPlan(engine, next);
    });
  };

  const queuePrompt = (task: string) => {
    if (queued.current.length >= 10) {
      append('notice', 'Prompt queue is full.');
      return;
    }
    queued.current.push(task);
    append('notice', 'Queued for the next turn: ' + task);
  };

  useInput((text, key) => {
    if ('coding' in props) {
      const stop = key.escape || (key.ctrl && text === 'c');
      if (stop && (gate.current === 'busy' || gate.current === 'approval')) {
        gate.current = 'busy';
        setApproval(false);
        setStatus('Stopping…');
        backend.current?.stdin.write('\x1ecancel\n');
        return;
      }
      if (gate.current === 'approval') {
        const answer = text.toLowerCase();
        const denied = answer === 'n' || key.return;
        if (!denied && answer !== 'y') return;
        gate.current = 'busy';
        setApproval(false);
        append('notice', denied ? 'Operation denied.' : 'Operation approved.');
        backend.current?.stdin.write(denied ? '\x1eapproval:no\n' : '\x1eapproval:yes\n');
        return;
      }
      if (key.ctrl && text === 'c' && gate.current !== 'busy') {
        exit();
        return;
      }
      if (gate.current === 'closed') return;
      if (key.return) {
        const task = takeInput();
        if (!task) return;
        if (gate.current === 'busy') {
          if (task.startsWith('/')) append('notice', 'Wait for the turn to end before using a command.');
          else queuePrompt(task);
        } else if (task === '/quit') exit();
        else sendCoding(task);
      } else editInput(text, key);
      return;
    }
    if (key.ctrl && text === 'c') {
      if (active.current) active.current.abort();
      else exit();
      return;
    }
    if (active.current && key.escape) {
      active.current.abort();
      return;
    }
    if (key.return) {
      const task = takeInput();
      if (!task) return;
      if (active.current) {
        if (task.startsWith('/')) append('notice', 'Wait for the turn to end before using a command.');
        else queuePrompt(task);
        return;
      }
      const command = runCommand(task, props.engine, props.usage);
      if (command) {
        if ('act' in command) {
          props.onAct();
          exit();
        } else if ('exit' in command) exit();
        else append('notice', command.text);
        return;
      }
      startPlan(props.engine, task);
      return;
    }
    editInput(text, key);
  });

  // Keep the editable row and its caret inside the terminal even after a large paste.
  const viewport = Math.max(2, Math.floor(((stdout.columns || 80) - 12) / 2));
  const first = Math.max(0, editor.cursor - Math.ceil(viewport / 2));
  const last = first + viewport;

  return (
    <Box flexDirection="column">
      <Static items={[null, ...log]}>
        {(entry, index) => {
          if (!entry) return <MercuryBanner key="banner" mode={coding ? 'act' : 'plan'} />;
          return (
            <Box key={index} marginTop={entry.kind === 'user' || entry.kind === 'answer' ? 1 : 0}>
              <Text color={entry.kind === 'tool' ? colors.muted : colors.text}>
                {entry.kind === 'user' && <Text bold color={colors.user}>› You  </Text>}
                {entry.kind === 'answer' && <Text bold color={colors.bright}>◉ Mercury  </Text>}
                {entry.kind === 'tool' && <Text bold color={entry.ok === undefined ? colors.copper :
                  entry.ok ? colors.success : colors.warning}>  {entry.ok === undefined ? '↳' : entry.ok ? '✓' : '!'} </Text>}
                {entry.text}
              </Text>
            </Box>
          );
        }}
      </Static>
      <Box paddingX={1} borderStyle="round" borderColor={status ? colors.copper : colors.border}>
        <Text wrap="truncate-end" color={status ? colors.bright : colors.text}>
          <Text color={status ? colors.copper : colors.user} bold>{status ? '◉ ' : '› '}</Text>
          {approval ? 'Approve operation? [y/N]' : <>
            {first > 0 ? '…' : ''}{editor.parts.slice(first, editor.cursor).join('')}
            {(!coding || gate.current !== 'closed') && <Text bold color={colors.bright}>▏</Text>}
            {editor.parts.slice(editor.cursor, last).join('')}{last < editor.parts.length ? '…' : ''}
            {editor.parts.length === 0 && <Text color={colors.muted}>
              {status ? 'Type a follow-up' : 'Ask Mercury about this workspace'}
            </Text>}
          </>}
        </Text>
      </Box>
      <Text wrap="truncate-end" color={status ? colors.copper : colors.muted}>{approval ? 'N to deny  ·  Esc to stop' :
        coding && gate.current === 'closed' ? 'Ctrl+C to close' :
        status ? `${status}  ·  Esc to stop` :
        coding ? [mode === 'act' ? 'Coding' : 'Plan', provider, '/help'].filter(Boolean).join('  ·  ') :
          '/act to code  ·  /help'}</Text>
    </Box>
  );
}
