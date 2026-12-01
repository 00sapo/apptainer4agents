import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

// Run the actual extension with mocked host APIs; no pi installation needed.
let source = readFileSync(new URL('../pi-wrapper/request.ts', import.meta.url), 'utf8');
source = source.replace(/^import .*;\n/gm, '').replace('export default function', 'function extension')
  .replace('pi: any', 'pi').replace(/params: \{[^}]+\}/, 'params')
  .replace('_id: string', '_id').replace('_signal: unknown', '_signal')
  .replace('_update: unknown', '_update').replace('ctx: any', 'ctx');
let tool, writes = [], shutdowns = 0;
const Type = { Object: x => x, String: x => x };
vm.runInNewContext(source + '\nextension(pi);', {
  Type, pi: { registerTool: t => { tool = t; } },
  writeFileSync: (...args) => writes.push(args),
});
for (const reason of [undefined, null, '', '  \n\t', 42]) {
  const result = await tool.execute('id', { directory: '/home/agent/project', reason }, null, null,
    { shutdown: () => shutdowns++ });
  assert.equal(result.isError, true);
  assert.match(result.content[0].text, /reason/i);
}
assert.equal(writes.length, 0);
assert.equal(shutdowns, 0);
await tool.execute('id', { directory: '/home/agent/project', reason: '  Run project tests  ' }, null, null,
  { shutdown: () => shutdowns++ });
assert.equal(JSON.parse(writes[0][1]).reason, 'Run project tests');
assert.equal(shutdowns, 1);
console.log('PASS: invalid reasons rejected without side effects; valid reason saved');
