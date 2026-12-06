import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync, writeFileSync, mkdirSync, readFileSync, existsSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import plugin from '../../index.js';

const LeosAgent = plugin.server;
import piExtension from '../../pi-extension.js';
import { pluginRoot, runPython } from '../../scripts/harness_bridge.js';

const root = resolve(import.meta.dirname, '../..');
process.env.LEOS_AGENT_PRICE_REFRESH = 'off';
process.env.LEOS_AGENT_ROOT = root;
const storage = mkdtempSync(join(tmpdir(), 'leo adapter test '));
process.env.LEOS_AGENT_LOCAL_PATH = storage;
test.after(() => rmSync(storage, { recursive: true, force: true }));

test('OpenCode corrects general to leo-standard within ceiling without adding a model field', async () => {
  const hooks = await LeosAgent({ directory: storage, client: { app: { agents: async () => ({ data: [
    { name: 'leo-standard', model: { providerID: 'openai', id: 'gpt-5.6-luna' } },
  ] }) } } });
  await hooks.event({ event: { type: 'message.updated', properties: { info: {
    sessionID: 's', model: { providerID: 'openai', id: 'gpt-5.6-sol' },
  } } } });
  const args = { subagent_type: 'general', prompt: 'Investigate the regression', description: 'Investigate' };
  await hooks['tool.execute.before']({ tool: 'task', sessionID: 's', callID: 'c' }, { args });
  assert.equal(args.subagent_type, 'leo-standard');
  assert.equal(args.prompt, 'Investigate the regression');
  assert.equal('model' in args, false);
});

test('OpenCode blocks over-ceiling task instead of falling back to deleted leo-parent', async () => {
  const hooks = await LeosAgent({ directory: storage, client: { app: { agents: async () => ({ data: [
    { name: 'leo-standard', model: { providerID: 'openai', id: 'gpt-5.6-terra' } },
  ] }) } } });
  await hooks.event({ event: { type: 'message.updated', properties: { info: {
    sessionID: 's', model: { providerID: 'openai', id: 'gpt-5.6-sol' },
  } } } });
  const args = { subagent_type: 'general', prompt: 'Investigate the regression', description: 'Investigate' };
  await assert.rejects(
    hooks['tool.execute.before']({ tool: 'task', sessionID: 's', callID: 'c' }, { args }),
    /native-profile-over-ceiling.*Do the work locally/
  );
});

test('OpenCode leaves unrelated tools untouched without querying agents', async () => {
  const hooks = await LeosAgent({ client: { app: { agents: () => { throw new Error('should not query'); } } } });
  assert.equal(hooks['tool.execute.after'], undefined);
  const args = { command: 'pwd' };
  await hooks['tool.execute.before']({ tool: 'bash' }, { args });
  assert.deepEqual(args, { command: 'pwd' });
});

test('Pi uses one skill discovery source, caches session payload, and handles undefined or duplicate prompt', async () => {
  const hooks = {};
  piExtension({ on: (name, callback) => { hooks[name] = callback; } });
  assert.equal(hooks.resources_discover, undefined);
  assert.equal(hooks.tool_call, undefined);
  assert.equal(hooks.tool_result, undefined);
  const first = await hooks.before_agent_start({ systemPrompt: 'original' });
  const second = await hooks.before_agent_start({ systemPrompt: 'original' });
  assert.equal(first.systemPrompt, second.systemPrompt);
  assert.ok(first.systemPrompt.startsWith('original\n\n'));
  assert.ok(first.systemPrompt.includes('Cost-aware delegation'));
  const undefPrompt = await hooks.before_agent_start({});
  assert.ok(undefPrompt.systemPrompt.startsWith('# Cost-aware delegation'));
  assert.equal(undefPrompt.systemPrompt.includes('undefined'), false);
  const alreadyPresent = await hooks.before_agent_start({ systemPrompt: first.systemPrompt });
  assert.equal(alreadyPresent, undefined);
});

const withRoot = async (value, body) => {
  const saved = process.env.LEOS_AGENT_ROOT;
  process.env.LEOS_AGENT_ROOT = value;
  try { return await body(); } finally { process.env.LEOS_AGENT_ROOT = saved; }
};

test('an env root without the payload is ignored in favour of the adapter directory', async () => {
  const empty = mkdtempSync(join(tmpdir(), 'leo not a root '));
  try {
    assert.equal(pluginRoot(new URL('../../index.js', import.meta.url)), root);
    await withRoot(empty, async () => {
      assert.equal(resolve(pluginRoot(new URL('../../index.js', import.meta.url))), root);
      const hooks = {};
      piExtension({ on: (name, callback) => { hooks[name] = callback; } });
      const result = await hooks.before_agent_start({ systemPrompt: 'original' });
      assert.ok(result.systemPrompt.includes('Cost-aware delegation'));
    });
  } finally { rmSync(empty, { recursive: true, force: true }); }
});

test('Pi renders a failing payload once per session, not once per turn', async () => {
  const fake = mkdtempSync(join(tmpdir(), 'leo failing root '));
  try {
    mkdirSync(join(fake, 'rules'));
    mkdirSync(join(fake, 'scripts'));
    writeFileSync(join(fake, 'rules/preferences.md'), 'x\n');
    const counter = join(fake, 'calls');
    writeFileSync(join(fake, 'scripts/emit_payload.py'),
      `import sys\nopen(${JSON.stringify(counter)}, "a").write("x")\nsys.exit(1)\n`);
    await withRoot(fake, async () => {
      const hooks = {};
      piExtension({ on: (name, callback) => { hooks[name] = callback; } });
      for (let turn = 0; turn < 3; turn += 1) {
        assert.equal(await hooks.before_agent_start({ systemPrompt: 'original' }), undefined);
      }
      assert.equal(readFileSync(counter, 'utf8'), 'x');
      await hooks.session_start({});
      await hooks.before_agent_start({ systemPrompt: 'original' });
      assert.equal(readFileSync(counter, 'utf8'), 'xx');
    });
  } finally { rmSync(fake, { recursive: true, force: true }); }
});

test('bridge handles spaces, unref background spawns, and terminates a hung script', async () => {
  const location = mkdtempSync(join(tmpdir(), 'leo bridge space '));
  try {
    mkdirSync(join(location, 'scripts'));
    writeFileSync(join(location, 'scripts/slow.py'), 'import time\ntime.sleep(10)\n');
    const start = Date.now();
    assert.equal(await runPython(location, 'pi', 'slow.py', [], {}, 100), null);
    assert.ok(Date.now() - start < 3000);
    writeFileSync(join(location, 'scripts/echo.py'), 'print("ok")\n');
    assert.equal((await runPython(location, 'pi', 'echo.py')).stdout.trim(), 'ok');
    const keepAlive = setInterval(() => {}, 50);
    try {
      const bg = await runPython(location, 'pi', 'echo.py', [], {}, 5000, { unref: true });
      assert.equal(bg.code, 0);
    } finally {
      clearInterval(keepAlive);
    }
  } finally { rmSync(location, { recursive: true, force: true }); }
});
