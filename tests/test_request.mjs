import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

// Exercise the real extension against a tiny in-memory filesystem.
let source = readFileSync(new URL('../src/a4a/assets/pi-wrapper/request.ts', import.meta.url), 'utf8');
source = source.replace(/^import .*;\n/gm, '').replace('export default function', 'function extension')
  .replace(/: any/g, '').replace(/params: \{[^}]+\}/g, 'params')
  .replaceAll('_id: string', '_id').replaceAll('_signal: unknown', '_signal')
  .replaceAll('_update: unknown', '_update');
const Type = { Object: x => x, String: x => x };

function setup({ notice, answer = true } = {}) {
  const files = new Map();
  if (notice) files.set('/run/a4a-pi/notice.txt', notice);
  const fs = {
    writeFileSync: (name, text) => files.set(name, text),
    renameSync: (from, to) => { files.set(to, files.get(from)); files.delete(from); },
    readFileSync: name => {
      if (!files.has(name)) throw Object.assign(new Error('ENOENT'), { code: 'ENOENT' });
      return files.get(name);
    },
    unlinkSync: name => files.delete(name),
  };
  const state = { files, tools: {}, handlers: {}, sent: [], confirmations: 0, toolsCalled: 0 };
  vm.runInNewContext(source + '\nextension(pi);', {
    Type, ...fs,
    pi: {
      registerTool: tool => { state.tools[tool.name] = tool; state.toolsCalled++; },
      on: (name, handler) => { state.handlers[name] = handler; },
      sendMessage: (message, options) => state.sent.push({ message, options }),
    },
  });
  state.ctx = {
    hasUI: true,
    ui: { confirm: async () => { state.confirmations++; return answer; } },
    // Event contexts do not expose message submission or editor helpers.
    sessionManager: { getSessionFile: () => '/run/a4a-pi/sessions/test.jsonl' },
  };
  state.request = () => {
    if (!state.files.has('/run/a4a-pi/request.json')) return null;
    return JSON.parse(state.files.get('/run/a4a-pi/request.json'));
  };
  return state;
}

// The sandbox instructions reach the model, and both tools exist.
const normal = setup();
assert.deepEqual(Object.keys(normal.tools).sort(), ['request_read_access', 'request_write_access', 'revoke_write_access']);
const prompt = await normal.handlers.before_agent_start({ systemPrompt: 'Original' });
assert.match(prompt.systemPrompt, /Original/);
assert.match(prompt.systemPrompt, /Bubblewrap/);
assert.match(prompt.systemPrompt, /root filesystem is writable/);
assert.match(prompt.systemPrompt, /install packages/);
assert.match(prompt.systemPrompt, /request_write_access/);
assert.match(prompt.systemPrompt, /revoke_write_access/);
assert.match(prompt.systemPrompt, /never \/root's identity/);
assert.match(prompt.systemPrompt, /host user's UID/);
assert.match(prompt.systemPrompt, /--ssh-agent/);
assert.match(prompt.systemPrompt, /preserve GNUPGHOME/);

// Empty, missing, and non-string reasons fail without a prompt or request.
for (const reason of [undefined, null, '', '  \n\t', 42]) {
  const result = await normal.tools.request_write_access.execute('id', { directory: '/home/agent/project', reason }, null, null, normal.ctx);
  assert.equal(result.isError, true);
  assert.match(result.content[0].text, /reason/i);
}
assert.equal(normal.confirmations, 0);
assert.equal(normal.request(), null);

// A valid request is confirmed, then published only after the transcript is saved.
const ok = await normal.tools.request_write_access.execute('id', { directory: '/home/agent/project', reason: '  Run tests  ' }, null, null, normal.ctx);
assert.equal(ok.isError, undefined);
assert.equal(normal.confirmations, 1);
assert.equal(normal.request(), null, 'must wait until the turn ends');
await normal.handlers.agent_end({}, normal.ctx);
assert.deepEqual(normal.request(), {
  directory: '/home/agent/project',
  reason: 'Run tests',
  approved: true,
  session: '/run/a4a-pi/sessions/test.jsonl',
});
await normal.handlers.agent_end({}, normal.ctx);
assert.equal(normal.files.has('/run/a4a-pi/request.tmp'), false);

// Denial is an error and publishes nothing.
const deniedState = setup({ answer: false });
const denied = await deniedState.tools.request_write_access.execute('id', { directory: '/home/agent/project', reason: 'test' }, null, null, deniedState.ctx);
assert.equal(denied.isError, true);
await deniedState.handlers.agent_end({}, deniedState.ctx);
assert.equal(deniedState.request(), null);

// Revocation is published for the supervisor.
const revokeState = setup();
await revokeState.tools.revoke_write_access.execute('id', { directory: '/home/agent/project', reason: 'done' }, null, null, revokeState.ctx);
await revokeState.handlers.agent_end({}, revokeState.ctx);
assert.equal(revokeState.request().action, 'revoke');

// Sensitive reads require their own approval and restart request.
const readState = setup();
await readState.tools.request_read_access.execute('id', { directory: '/home/agent/.aws/config', reason: 'Read profile' }, null, null, readState.ctx);
assert.equal(readState.confirmations, 1);
assert.equal(readState.request(), null);
await readState.handlers.agent_end({}, readState.ctx);
assert.equal(readState.request().action, 'read');
assert.equal(readState.request().approved, true);

// Ordinary startup is silent.
await normal.handlers.session_start({}, normal.ctx);
assert.equal(normal.sent.length, 0);

// After a supervisor restart, the notice triggers exactly one automatic turn.
const restarted = setup({ notice: 'Write access was granted to /home/agent/project.' });
await restarted.handlers.session_start({}, restarted.ctx);
await restarted.handlers.session_start({}, restarted.ctx);
assert.equal(restarted.sent.length, 1);
assert.match(restarted.sent[0].message.content, /Pi restarted/);
assert.match(restarted.sent[0].message.content, /Write access was granted/);
assert.match(restarted.sent[0].message.content, /Continue the previous task/);
assert.equal(restarted.sent[0].message.display, true);
assert.equal(restarted.sent[0].options.triggerTurn, true);
assert.equal(restarted.sent[0].options.deliverAs, 'followUp');

console.log('PASS: tools, validation, approval/denial, restart notice, no ordinary notices');
