import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { EventEmitter } from 'node:events';
import { existsSync, mkdtempSync, rmSync } from 'node:fs';
import net from 'node:net';
import { homedir, tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

// Synthetic end-to-end check: the installed host herdr pi integration, a real
// herdr_bridge.py filter and a fake herdr socket. Nothing runs on the real host.
const root = dirname(dirname(fileURLToPath(import.meta.url)));
const herdrPath = process.env.HERDR_AGENT_STATE || join(homedir(), '.pi/agent/extensions/herdr-agent-state.ts');
if (!existsSync(herdrPath)) {
  console.log(`SKIP: installed herdr integration not found at ${herdrPath}`);
  process.exit(0);
}

const bridgeCode = `
import sys, herdr_bridge
herdr_bridge.start(sys.argv[1], sys.argv[2], sys.argv[3])
print('ready', flush=True)
sys.stdin.read()
`;

const dir = mkdtempSync(join(tmpdir(), 'a4a-herdr-'));
const upstreamPath = join(dir, 'host.sock');
const bridgePath = join(dir, 'bridge.sock');
const received = [];
const clients = new Set();
const upstream = net.createServer(socket => {
  clients.add(socket);
  let buffer = '';
  socket.setEncoding('utf8');
  socket.on('error', () => {});
  socket.on('data', chunk => {
    buffer += chunk;
    for (let index; (index = buffer.indexOf('\n')) >= 0;) {
      const line = buffer.slice(0, index).trim();
      buffer = buffer.slice(index + 1);
      if (!line) continue;
      received.push(JSON.parse(line));
      socket.write('{"ok":true}\n');
    }
  });
});

let bridge;
let bridgeLog = '';
try {
  await new Promise(resolve => upstream.listen(upstreamPath, resolve));
  bridge = spawn('python3', ['-c', bridgeCode, bridgePath, upstreamPath, 'pane-launch'], {
    env: { ...process.env, PYTHONPATH: join(root, 'src/a4a/assets/pi-wrapper') },
    stdio: ['pipe', 'pipe', 'pipe'],
  });
  bridge.stdout?.setEncoding('utf8');
  bridge.stderr?.setEncoding('utf8');
  bridge.stdout?.on('data', text => { bridgeLog += text; });
  bridge.stderr?.on('data', text => { bridgeLog += text; });
  bridge.on('error', error => { bridgeLog += `spawn error: ${error.message}`; });

  const waitFor = async (predicate, what, timeout = 5000) => {
    const deadline = Date.now() + timeout;
    while (Date.now() < deadline) {
      if (predicate()) return;
      await new Promise(resolve => setTimeout(resolve, 10));
    }
    throw new Error(`timed out waiting for ${what}; bridge=${bridgeLog.trim()}; received=${JSON.stringify(received)}`);
  };
  await waitFor(() => bridgeLog.includes('ready'), 'herdr bridge readiness');

  process.env.HERDR_ENV = '1';
  process.env.HERDR_SOCKET_PATH = bridgePath;
  process.env.HERDR_PANE_ID = 'pane-launch';
  const { default: herdrExtension } = await import(pathToFileURL(herdrPath).href);

  // Same shape as Pi's shared event bus, without any request.ts VM involved.
  const emitter = new EventEmitter();
  const bus = {
    on: (channel, handler) => { emitter.on(channel, handler); return () => emitter.off(channel, handler); },
    emit: (channel, data) => emitter.emit(channel, data),
  };
  const handlers = {};
  herdrExtension({ events: bus, on: (name, handler) => { handlers[name] = handler; } });

  const sessionFile = join(dir, 'sessions', 'test.jsonl');
  const ctx = {
    mode: 'tui', isIdle: () => true,
    sessionManager: { getSessionFile: () => sessionFile, getSessionId: () => 'test-session' },
  };
  const states = () => received.filter(message => message.method === 'pane.report_agent')
    .map(message => message.params.state);

  await handlers.session_start({ reason: 'startup' }, ctx);
  await waitFor(() => states().at(-1) === 'idle', 'initial idle report');
  await handlers.agent_start({}, ctx);
  await waitFor(() => states().at(-1) === 'working', 'working report after agent_start');

  bus.emit('herdr:blocked', { active: true, label: 'Write access approval' });
  await waitFor(() => states().at(-1) === 'blocked', 'blocked report while waiting');
  bus.emit('herdr:blocked', { active: false });
  await waitFor(() => states().at(-1) === 'working', 'working report after approval');

  assert.deepEqual(states(), ['idle', 'working', 'blocked', 'working']);
  const blocked = received.filter(message => message.method === 'pane.report_agent')
    .find(message => message.params.state === 'blocked');
  assert.equal(blocked.params.message, 'Write access approval');
  assert.equal(blocked.params.pane_id, 'pane-launch');
  assert.equal(blocked.params.agent, 'pi');
  assert.equal(blocked.params.source, 'herdr:pi');
  assert.ok(received.every(message => ['pane.report_agent', 'pane.report_agent_session'].includes(message.method)),
    'the bridge forwards only agent reporting');

  // The same bridge still refuses non-reporting methods.
  const denied = await new Promise((resolve, reject) => {
    const client = net.createConnection(bridgePath);
    let text = '';
    client.setEncoding('utf8');
    client.on('connect', () => client.end(JSON.stringify({ method: 'pane.send_text', params: {} }) + '\n'));
    client.on('data', chunk => { text += chunk; });
    client.on('end', () => resolve(text));
    client.on('error', reject);
  });
  assert.match(denied, /denied/);
  console.log('PASS: herdr blocked event reaches the pane as blocked then working through the filtered bridge');
} finally {
  if (bridge) {
    bridge.stdin?.end();
    await new Promise(resolve => {
      bridge.once('exit', resolve);
      setTimeout(resolve, 2000).unref();
    });
    if (bridge.exitCode === null) bridge.kill();
  }
  for (const client of clients) client.destroy();
  await new Promise(resolve => upstream.close(resolve));
  rmSync(dir, { recursive: true, force: true });
}
