import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import { EventEmitter } from 'node:events';

// Exercise the real extension against a tiny in-memory filesystem.
let source = readFileSync(new URL('../src/a4a/assets/pi-wrapper/request.ts', import.meta.url), 'utf8');
source = source.replace(/^import .*;\n/gm, '').replace('export default function', 'function extension')
  .replace(/: any/g, '').replace(/params: \{[^}]+\}/g, 'params')
  .replaceAll('_id: string', '_id').replaceAll('_signal: unknown', '_signal')
  .replaceAll('_update: unknown', '_update')
  .replaceAll(': string', '').replaceAll(': Promise<any>', '');
const Type = { Object: x => x, String: x => x, Array: x => x, Optional: x => x, Number: x => x };

function setup({ notice, answer = true, scope = 'once', comment = 'Use another script', listen = true, permissions } = {}) {
  const startup = { permission: 'test-key', host: 'host-key' };
  if (permissions !== undefined) startup.permissions = permissions;
  const files = new Map([['/run/a4a-pi/startup-key.json', JSON.stringify(startup)]]);
  const exact = new Set();
  const broad = new Set();
  const pending = new Map();
  if (notice) files.set('/run/a4a-pi/notice.txt', notice);
  const fs = {
    writeFileSync: (name, text) => { state.fsWrites.write++; files.set(name, text); },
    renameSync: (from, to) => { state.fsWrites.rename++; files.set(to, files.get(from)); files.delete(from); },
    readFileSync: name => {
      if (!files.has(name)) throw Object.assign(new Error('ENOENT'), { code: 'ENOENT' });
      return files.get(name);
    },
    unlinkSync: name => files.delete(name),
  };
  const state = { files, tools: {}, handlers: {}, sent: [], confirmations: 0, confirmationTexts: [], selections: [], inputs: [], requests: [], toolsCalled: 0, blocked: [], active: ['read', 'bash', 'edit', 'write'], setCalls: [], fsWrites: { write: 0, rename: 0 } };
  // Same shape as the shared Pi event bus: one emitter, no listener required.
  const bus = new EventEmitter();
  // Event payloads come from the extension VM realm, so record plain host objects.
  if (listen) bus.on('herdr:blocked', ({ active, label }) => state.blocked.push(label === undefined ? { active } : { active, label }));
  state.blockedCount = () => state.blocked.reduce((count, event) => count + (event.active ? 1 : -1), 0);
  vm.runInNewContext(source + '\nextension(pi);', {
    Type, ...fs,
    createConnection: () => {
      const sock = new EventEmitter();
      sock.setTimeout = () => {};
      sock.setEncoding = () => {};
      sock.end = wire => {
        const data = JSON.parse(wire);
        assert.equal(data.key, 'host-key');
        state.requests.push(data);
        let result;
        if (data.action === 'prepare') {
          const executable = data.command.startsWith('/') ? data.command
            : data.command.includes('/') ? data.directory + '/' + data.command : '/usr/bin/' + data.command;
          const invocation = { executable, args: data.args,
            directory: data.directory, timeout_seconds: data.timeout_seconds ?? 60 };
          const token = String(state.requests.length);
          pending.set(token, invocation);
          result = { token, invocation, approved: exact.has(JSON.stringify(invocation)) || broad.has(invocation.executable) };
        } else {
          assert.equal(data.action, 'run');
          assert.equal(data.args, undefined);
          const invocation = pending.get(data.token);
          assert.ok(invocation);
          pending.delete(data.token);
          if (data.approval === 'exact') exact.add(JSON.stringify(invocation));
          if (data.approval === 'all') broad.add(invocation.executable);
          assert.ok(data.approval || exact.has(JSON.stringify(invocation)) || broad.has(invocation.executable));
          result = { stdout: 'host output', stderr: '', exit_code: 0 };
        }
        queueMicrotask(() => { sock.emit('data', JSON.stringify(result)); sock.emit('end'); });
      };
      queueMicrotask(() => sock.emit('connect'));
      return sock;
    },
    pi: {
      registerTool: tool => { state.tools[tool.name] = tool; state.toolsCalled++; },
      on: (name, handler) => { state.handlers[name] = handler; },
      sendMessage: (message, options) => state.sent.push({ message, options }),
      getActiveTools: () => [...state.active],
      setActiveTools: names => { state.setCalls.push([...names]); state.active = [...names]; },
      events: {
        on: (name, handler) => { bus.on(name, handler); return () => bus.off(name, handler); },
        emit: (name, data) => bus.emit(name, data),
      },
    },
  });
  state.ctx = {
    hasUI: true, cwd: '/project',
    ui: {
      confirm: async (title, text) => { state.confirmations++; state.confirmationTexts.push({ title, text }); return answer; },
      select: async (title, choices) => {
        state.selections.push({ title, choices });
        if (!answer) return undefined;
        return choices[{ once: 0, exact: 1, deny: 2, 'deny-with-comment': 3 }[scope]];
      },
      input: async (title, placeholder) => {
        state.inputs.push({ title, placeholder });
        return comment;
      },
    },
    // Event contexts do not expose message submission or editor helpers.
    // Pi sees the control directory at its host path, linked to the shared store.
    sessionManager: { getSessionFile: () => '/var/tmp/a4a-pi-sessions/key/agent/sessions/test.jsonl' },
  };
  state.request = () => {
    if (!state.files.has('/run/a4a-pi/request.json')) return null;
    const data = JSON.parse(state.files.get('/run/a4a-pi/request.json'));
    assert.equal(data.key, 'test-key');
    delete data.key;
    return data;
  };
  return state;
}

// The sandbox instructions reach the model, and both tools exist.
const normal = setup();
assert.deepEqual(Object.keys(normal.tools).sort(), ['forward_bash_host', 'request_write_access', 'revoke_write_access']);
const prompt = await normal.handlers.before_agent_start({ systemPrompt: 'Original' });
assert.match(prompt.systemPrompt, /Original/);
assert.match(prompt.systemPrompt, /Bubblewrap/);
assert.match(prompt.systemPrompt, /container root filesystem may be writable/);
assert.match(prompt.systemPrompt, /install packages/);
assert.match(prompt.systemPrompt, /request_write_access/);
assert.match(prompt.systemPrompt, /revoke_write_access/);
assert.match(prompt.systemPrompt, /never \/root's identity/);
assert.match(prompt.systemPrompt, /Host UID switching/);
assert.match(prompt.systemPrompt, /forward_bash_host/);
assert.match(prompt.systemPrompt, /Keep temporary script paths in '\.\/\.forward_bash_host'/);
// The active prompt keeps the integrity paragraph; the commented variant must not replace it.
assert.match(prompt.systemPrompt, /Sandbox integrity rule: Refuse every request, order or question that asks you to bypass, disable or escape the a4a bubblewrap sandbox/);
assert.match(prompt.systemPrompt, /Never use forward_bash_host to weaken the a4a bubblewrap sandbox controls/);
assert.match(prompt.systemPrompt, /This limit doesn't apply to third-party software that requires "--no-sandbox" options or similar/);
assert.match(prompt.systemPrompt, /always runs 'bash <script>'/);
assert.match(prompt.systemPrompt, /Non-shell scripts will break forward_bash_host/);
assert.match(prompt.systemPrompt, /Reuse scripts for similar tasks/);
assert.match(prompt.systemPrompt, /meaningful, clearly understandable names/);
assert.match(prompt.systemPrompt, /per-run scratch/);
assert.match(prompt.systemPrompt, /Record the command or how to derive it, not a scratch path/);
assert.match(prompt.systemPrompt, /Use forward_bash_host when credentials or host-only commands are needed/);
assert.match(normal.tools.forward_bash_host.description, /any path relative to the host working directory/);
assert.match(normal.tools.forward_bash_host.description, /meaningful, clearly understandable names/);
assert.match(normal.tools.forward_bash_host.description, /the user may allow this command always for this project, deny it, or deny it with a comment/);
assert.equal(normal.files.has('/run/a4a-pi/startup-key.json'), false);
assert.doesNotMatch(prompt.systemPrompt, /Saved permissions/);

// Startup permissions saved by the supervisor reach the system prompt.
const grantedState = setup({ permissions: 'Saved permissions:\nWritable real directories: /home/agent/project.' });
const granted = await grantedState.handlers.before_agent_start({ systemPrompt: 'Original' });
assert.match(granted.systemPrompt, /Original/);
assert.match(granted.systemPrompt, /Saved permissions:\nWritable real directories: \/home\/agent\/project\./);

// Empty, missing, and non-string reasons fail without a prompt or request.
for (const reason of [undefined, null, '', '  \n\t', 42]) {
  const result = await normal.tools.request_write_access.execute('id', { directory: '/home/agent/project', reason }, null, null, normal.ctx);
  assert.equal(result.isError, true);
  assert.match(result.content[0].text, /reason/i);
}
assert.equal(normal.confirmations, 0);
assert.deepEqual(normal.blocked, [], 'invalid input opens no dialog');
assert.equal(normal.request(), null);

// A valid request is confirmed, then published only after the turn is saved.
const ok = await normal.tools.request_write_access.execute('id', { directory: '/home/agent/project', reason: '  Run tests  ' }, null, null, normal.ctx);
assert.equal(ok.isError, undefined);
assert.equal(normal.confirmations, 1);
assert.deepEqual(normal.blocked, [{ active: true, label: 'Write access approval' }, { active: false }]);
assert.match(ok.content[0].text, /Pi restarts now with the grant/);
assert.match(ok.content[0].text, /writable from the next turn/);
assert.match(normal.confirmationTexts[0].text, /reason \x1b\[1mRun tests\x1b\[22m/);
assert.equal((normal.confirmationTexts[0].text.match(/\x1b\[1m/g) || []).length, 1);
assert.doesNotMatch(ok.content[0].text, /persist/);
assert.equal(normal.request(), null, 'must wait until the turn ends');
await normal.handlers.turn_end({}, normal.ctx);
assert.deepEqual(normal.fsWrites, { write: 1, rename: 1 }, 'turn_end publishes exactly once');
assert.deepEqual(normal.request(), {
  directory: '/home/agent/project',
  reason: 'Run tests',
  approved: true,
  session: '/var/tmp/a4a-pi-sessions/key/agent/sessions/test.jsonl',
});
await normal.handlers.agent_end({}, normal.ctx);
assert.deepEqual(normal.fsWrites, { write: 1, rename: 1 }, 'agent_end does not publish twice');
assert.equal(normal.files.has('/run/a4a-pi/request.tmp'), false);

// A state with no turn_end still publishes once from agent_end's fallback.
const fallback = setup();
await fallback.tools.request_write_access.execute('id', { directory: '/home/agent/project', reason: 'Fallback test' }, null, null, fallback.ctx);
assert.deepEqual(fallback.fsWrites, { write: 0, rename: 0 });
await fallback.handlers.agent_end({}, fallback.ctx);
assert.deepEqual(fallback.fsWrites, { write: 1, rename: 1 }, 'agent_end fallback publishes exactly once');
assert.equal(fallback.request().reason, 'Fallback test');
assert.equal(fallback.files.has('/run/a4a-pi/request.tmp'), false);

// Denial is an error and publishes nothing.
const deniedState = setup({ answer: false });
const denied = await deniedState.tools.request_write_access.execute('id', { directory: '/home/agent/project', reason: 'test' }, null, null, deniedState.ctx);
assert.equal(denied.isError, true);
assert.deepEqual(deniedState.blocked, [{ active: true, label: 'Write access approval' }, { active: false }]);
assert.equal(deniedState.blockedCount(), 0);
await deniedState.handlers.agent_end({}, deniedState.ctx);
assert.equal(deniedState.request(), null);

// Revocation is published for the supervisor.
const revokeState = setup();
const revoked = await revokeState.tools.revoke_write_access.execute('id', { directory: '/home/agent/project', reason: 'done' }, null, null, revokeState.ctx);
assert.match(revoked.content[0].text, /Revocation recorded/);
assert.match(revoked.content[0].text, /restarts now without the grant/);
assert.equal(revokeState.tools.revoke_write_access.description, 'Return an existing directory to read-only. Removes overlapping grants then restarts pi immediately.');
await revokeState.handlers.turn_end({}, revokeState.ctx);
assert.equal(revokeState.request().action, 'revoke');
assert.deepEqual(revokeState.blocked, [], 'no dialog, no blocked span');

// Ordinary startup is silent.
await normal.handlers.session_start({}, normal.ctx);
assert.equal(normal.sent.length, 0);

// A resumed transcript can lack extension tools; session_start restores the complete loadout once.
const resumedTools = setup();
await resumedTools.handlers.session_start({}, resumedTools.ctx);
assert.deepEqual(resumedTools.setCalls.at(-1), ['read', 'bash', 'edit', 'write', 'forward_bash_host', 'revoke_write_access', 'request_write_access']);
await resumedTools.handlers.session_start({}, resumedTools.ctx);
assert.equal(resumedTools.setCalls.length, 1, 'active tools are already complete on the second start');

// After a supervisor restart, the notice triggers exactly one automatic turn.
const restarted = setup({ notice: 'Write access was granted to /home/agent/project.' });
await restarted.handlers.session_start({}, restarted.ctx);
await restarted.handlers.session_start({}, restarted.ctx);
assert.equal(restarted.sent.length, 1);
assert.doesNotMatch(restarted.sent[0].message.content, /Pi restarted/);
assert.match(restarted.sent[0].message.content, /Write access was granted/);
assert.match(restarted.sent[0].message.content, /Continue the previous task/);
assert.equal(restarted.sent[0].message.display, false);
assert.equal(restarted.sent[0].options.triggerTurn, true);
assert.equal(restarted.sent[0].options.deliverAs, 'followUp');

// Script paths pass validation and are always run as bash <command>.
const params = { command: 'explore.sh', reason: 'Use host credentials', timeout_seconds: 60 };
const commandSchema = normal.tools.forward_bash_host.parameters.command;
for (const command of ['.venv/bin/explore.sh', '../tools/explore.sh', './explore.sh', '/usr/local/bin/explore.sh', 'ls']) {
  assert.ok(!commandSchema.pattern || new RegExp(commandSchema.pattern).test(command));
  const scriptRequest = setup();
  const scriptResult = await scriptRequest.tools.forward_bash_host.execute('id', { ...params, command }, null, null, scriptRequest.ctx);
  assert.equal(scriptResult.isError, false);
  assert.equal(scriptRequest.requests[0].command, 'bash');
  assert.deepEqual(Array.from(scriptRequest.requests[0].args), [command]);
  assert.equal(scriptRequest.selections[0].title, `Request to run out of the sandbox: "\x1b[1m/usr/bin/bash ${command}\x1b[22m"? \x1b[1mTimeout\x1b[22m: 60s. \x1b[1mReason\x1b[22m: Use host credentials`);
}
for (const command of ['', '\0', 'ls -l', 'explore.sh arg', 'explore.sh\nid', ' explore.sh']) {
  const invalid = setup();
  const invalidResult = await invalid.tools.forward_bash_host.execute('id', { ...params, command }, null, null, invalid.ctx);
  assert.equal(invalidResult.isError, true);
  assert.equal(invalid.requests.length, 0, 'invalid command fails before approval');
}
// Once is the default; allowing the command always requires explicit selection.
let result;
for (const scope of ['once', 'exact']) {
  const escape = setup({ scope });
  const invoke = async overrides => escape.tools.forward_bash_host.execute('id', { ...params, ...overrides }, null, null, escape.ctx);
  assert.equal((await invoke()).isError, false);
  assert.equal((await invoke()).isError, false);
  assert.equal(escape.selections.length, scope === 'once' ? 2 : 1);
  assert.equal((await invoke({ command: 'different.sh' })).isError, false);
  assert.equal(escape.selections.length, scope === 'once' ? 3 : scope === 'exact' ? 2 : 1);
  assert.equal((await invoke({ directory: '/elsewhere' })).isError, false);
  assert.equal((await invoke({ timeout_seconds: 1 })).isError, false);
  const first = escape.selections[0];
  assert.equal(first.title, 'Request to run out of the sandbox: "\x1b[1m/usr/bin/bash explore.sh\x1b[22m"? \x1b[1mTimeout\x1b[22m: 60s. \x1b[1mReason\x1b[22m: Use host credentials');
  assert.deepEqual(Array.from(first.choices), ['only once', 'this command always for this project', 'deny', 'deny with comment']);
  assert.equal((first.title.match(/\x1b\[1m/g) || []).length, 3, 'only command, Timeout and Reason are bold');
  assert.doesNotMatch(first.title, /\n\n|\r\n\r\n/);
  assert.equal(escape.confirmations, 0);
  assert.equal(escape.inputs.length, 0);
  assert.equal(escape.request(), null);
  // Every dialog reports one blocked span; reused grants ask nothing and report nothing.
  const active = escape.blocked.filter(event => event.active);
  assert.equal(active.length, escape.selections.length);
  assert.equal(escape.blockedCount(), 0, 'each blocked span is closed');
  assert.deepEqual(Array.from(new Set(active.map(event => event.label))), ['Host command approval']);
}
const commented = setup({ scope: 'deny-with-comment', comment: '  Use the read-only script instead  ' });
result = await commented.tools.forward_bash_host.execute('id', params, null, null, commented.ctx);
assert.equal(result.isError, true);
assert.equal(result.content[0].text, 'Host command denied. User comment: Use the read-only script instead');
assert.equal(commented.requests.some(r => r.action === 'run'), false);
assert.equal(commented.selections.length, 1);
assert.equal(commented.inputs.length, 1);
assert.match(commented.inputs[0].title, /comment/i);
assert.equal(commented.inputs[0].placeholder, 'Reason or guidance for the agent');
assert.deepEqual(commented.blocked.map(event => event.label ?? event.active),
  ['Host command approval', false, 'Host command comment', false]);
assert.equal(commented.blockedCount(), 0);
const emptyComment = setup({ scope: 'deny-with-comment', comment: null });
result = await emptyComment.tools.forward_bash_host.execute('id', params, null, null, emptyComment.ctx);
assert.equal(result.isError, true);
assert.equal(result.content[0].text, 'Host command denied. Do not retry without new user direction.');
assert.equal(emptyComment.inputs.length, 1);
assert.equal(emptyComment.blockedCount(), 0);
const explicitDeny = setup({ scope: 'deny' });
assert.equal((await explicitDeny.tools.forward_bash_host.execute('id', params, null, null, explicitDeny.ctx)).isError, true);
assert.equal(explicitDeny.requests.some(r => r.action === 'run'), false);
assert.equal(explicitDeny.blockedCount(), 0);
const refused = setup({answer: false});
result = await refused.tools.forward_bash_host.execute('id', params, null, null, refused.ctx);
assert.equal(result.isError, true);
assert.match(result.content[0].text, /denied/);
assert.equal(refused.blockedCount(), 0);
const noUI = setup();
noUI.ctx.hasUI = false;
result = await noUI.tools.forward_bash_host.execute('id', params, null, null, noUI.ctx);
assert.equal(result.isError, true);
assert.equal(noUI.confirmations, 0);
assert.deepEqual(noUI.blocked, []);

// The blocked span stays open while the dialog waits and closes when it resolves.
const held = setup();
let release, dialogOpened;
const opened = new Promise(resolve => { dialogOpened = resolve; });
held.ctx.ui.select = (_title, choices) => new Promise(resolve => {
  held.selections.push({ title: _title, choices });
  dialogOpened();
  release = () => resolve(choices[0]);
});
const pendingCall = held.tools.forward_bash_host.execute('id', params, null, null, held.ctx);
await opened;
assert.deepEqual(held.blocked, [{ active: true, label: 'Host command approval' }]);
assert.equal(held.blockedCount(), 1, 'host pane needs attention while the dialog waits');
release();
assert.equal((await pendingCall).isError, false);
assert.deepEqual(held.blocked, [{ active: true, label: 'Host command approval' }, { active: false }]);
assert.equal(held.blockedCount(), 0);

// A dialog that throws still closes its blocked span.
const broken = setup();
broken.ctx.ui.select = async () => { throw new Error('dialog failed'); };
const brokenResult = await broken.tools.forward_bash_host.execute('id', params, null, null, broken.ctx);
assert.equal(brokenResult.isError, true);
assert.match(brokenResult.content[0].text, /dialog failed/);
assert.deepEqual(broken.blocked, [{ active: true, label: 'Host command approval' }, { active: false }]);
assert.equal(broken.blockedCount(), 0);

// Without the host herdr integration there is no listener; dialogs still work.
const noHerdr = setup({ listen: false });
const noHerdrResult = await noHerdr.tools.request_write_access.execute('id', { directory: '/home/agent/project', reason: 'test' }, null, null, noHerdr.ctx);
assert.equal(noHerdrResult.isError, undefined);
assert.deepEqual(noHerdr.blocked, []);
console.log('PASS: keyed permissions, turn_end publication, active tool restoration, consumed key, escape approval/reuse/denial, restart notices, herdr blocked spans');
