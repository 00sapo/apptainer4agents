import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
let source = readFileSync(new URL('../pi-wrapper/request.ts', import.meta.url), 'utf8');
source = source.replace(/^import .*;\n/gm, '').replace('export default function', 'function extension')
  .replace(/: any/g, '').replace(/params: \{[^}]+\}/g, 'params')
  .replaceAll('_id: string', '_id').replaceAll('_signal: unknown', '_signal').replaceAll('_update: unknown', '_update');
let tool, writes = [], renames = [], handlers = {}, tools = {};
const Type = { Object: x => x, String: x => x };
vm.runInNewContext(source + '\nextension(pi);', {
  Type, pi: { registerTool: t => { tools[t.name] = t; tool = t; }, on: (name, fn) => handlers[name] = fn },
  writeFileSync: (...args) => writes.push(args), renameSync: (...args) => renames.push(args),
});
let answer = true, confirmations = 0;
const ctx = { hasUI: true, ui: { confirm: async () => { confirmations++; return answer; } }, sessionManager: { getSessionFile: () => '/run/a4a-pi/sessions/test.jsonl' } };
for (const reason of [undefined, null, '', '  \n\t', 42]) {
  const result = await tool.execute('id', { directory: '/home/agent/project', reason }, null, null, ctx);
  assert.equal(result.isError, true);
  assert.match(result.content[0].text, /reason/i);
}
assert.equal(writes.length, 0);
const prompt = await handlers.before_agent_start({ systemPrompt: 'Original' });
assert.match(prompt.systemPrompt, /Original/);
assert.match(prompt.systemPrompt, /Bubblewrap/);
assert.match(prompt.systemPrompt, /request_write_access/);
await tool.execute('id', { directory: '/home/agent/project', reason: '  Run project tests  ' }, null, null, ctx);
assert.equal(writes.length, 0, 'must wait until transcript is saved');
await handlers.agent_end({}, ctx);
assert.equal(JSON.parse(writes[0][1]).reason, 'Run project tests');
assert.equal(JSON.parse(writes[0][1]).session, ctx.sessionManager.getSessionFile());
assert.equal(renames.length, 1);
await handlers.agent_end({}, ctx);
assert.equal(writes.length, 1);
assert.equal(confirmations, 1);
assert.equal(JSON.parse(writes[0][1]).approved, true);
answer = false;
const denied = await tool.execute('id', { directory: '/home/agent/project', reason: 'test' }, null, null, ctx);
assert.equal(denied.isError, true);
await handlers.agent_end({}, ctx);
assert.equal(writes.length, 1);
await tools.revoke_write_access.execute('id', { directory: '/home/agent/project', reason: 'done' }, null, null, ctx);
await handlers.agent_end({}, ctx);
assert.equal(JSON.parse(writes[1][1]).action, 'revoke');
console.log('PASS: both tools, validation, UI approval/denial, instructions and deferred requests');
