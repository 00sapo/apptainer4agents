import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
let source = readFileSync(new URL('../pi-wrapper/request.ts', import.meta.url), 'utf8');
source = source.replace(/^import .*;\n/gm, '').replace('export default function', 'function extension')
  .replace(/: any/g, '').replace(/params: \{[^}]+\}/, 'params')
  .replace('_id: string', '_id').replace('_signal: unknown', '_signal').replace('_update: unknown', '_update');
let tool, writes = [], renames = [], handlers = {};
const Type = { Object: x => x, String: x => x };
vm.runInNewContext(source + '\nextension(pi);', {
  Type, pi: { registerTool: t => { tool = t; }, on: (name, fn) => handlers[name] = fn },
  writeFileSync: (...args) => writes.push(args), renameSync: (...args) => renames.push(args),
});
const ctx = { sessionManager: { getSessionFile: () => '/run/a4a-pi/sessions/test.jsonl' } };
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
console.log('PASS: instructions, validation, saved-session check, deferred atomic request');
