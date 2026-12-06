// Host-faithful simulations of the OpenCode dispatch hook.
import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync, readFileSync, existsSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import plugin from '../../index.js';

const LeosAgent = plugin.server;

const root = resolve(import.meta.dirname, '../..');
const sandbox = mkdtempSync(join(tmpdir(), 'leo enforcement '));
const storage = join(sandbox, 'local');
Object.assign(process.env, {
  LEOS_AGENT_PRICE_REFRESH: 'off', LEOS_AGENT_ROOT: root, LEOS_AGENT_LOCAL_PATH: storage, LEOS_AGENT_DISPATCH_GUARD: 'on',
  HOME: sandbox, CLAUDE_CONFIG_DIR: join(sandbox, 'claude'), CODEX_HOME: join(sandbox, 'codex'),
  HERMES_HOME: join(sandbox, 'hermes'), PI_CODING_AGENT_DIR: join(sandbox, 'pi'),
  OPENCODE_CONFIG_DIR: join(sandbox, 'opencode'), OPENCODE_CONFIG: join(sandbox, 'opencode.json'),
  XDG_CONFIG_HOME: join(sandbox, 'xdg'),
});
delete process.env.LEOS_AGENT_HARNESS;
test.after(() => rmSync(sandbox, { recursive: true, force: true }));

const rows = () => {
  const path = join(storage, 'dispatch.jsonl');
  return existsSync(path) ? readFileSync(path, 'utf8').trim().split('\n').map((l) => JSON.parse(l)) : [];
};

const opencode = async (standardModel = 'gpt-5.6-luna') => {
  const hooks = await LeosAgent({ directory: sandbox, client: { app: { agents: async () => ({ data: [
    { name: 'leo-standard', model: { providerID: 'openai', id: standardModel } },
  ] }) } } });
  await hooks.event({ event: { type: 'message.updated', properties: { info: {
    sessionID: 's', model: { providerID: 'openai', id: 'gpt-5.6-sol' },
  } } } });
  return hooks;
};

const hostRunsTask = async (hooks, args) => {
  await hooks['tool.execute.before']({ tool: 'task', sessionID: 's', callID: 'c' }, { args });
  return args;
};

test('OpenCode applies a correction to the object the host executes', async () => {
  const hooks = await opencode('gpt-5.6-luna');
  const args = { subagent_type: 'general', prompt: 'Investigate', description: 'd', command: 'review' };
  const executed = await hostRunsTask(hooks, args);
  assert.equal(executed, args);
  assert.deepEqual(executed, { subagent_type: 'leo-standard', prompt: 'Investigate', description: 'd', command: 'review' });
  const row = rows().at(-1);
  assert.equal(row.decision, 'correct');
  assert.equal(row.agent, 'leo-standard');
  assert.equal(row.tier, 'standard');
});

test('OpenCode blocks a correction it cannot apply', async () => {
  const hooks = await opencode('gpt-5.6-luna');
  const args = Object.freeze({ subagent_type: 'general', prompt: 'Investigate', description: 'd' });
  await assert.rejects(hostRunsTask(hooks, args), /correction-not-applied.*subagent_type="leo-standard"/);
  assert.equal(args.subagent_type, 'general');
});

test('OpenCode refuses an over-ceiling lens and blocks other over-ceiling profiles locally', async () => {
  const terra = { providerID: 'openai', id: 'gpt-5.6-terra' };
  const hooks = await LeosAgent({ directory: sandbox, client: { app: { agents: async () => ({ data: [
    { name: 'leo-lens', model: terra }, { name: 'leo-standard', model: terra },
  ] }) } } });
  await hooks.event({ event: { type: 'message.updated', properties: { info: {
    sessionID: 's', model: { providerID: 'openai', id: 'gpt-5.6-sol' },
  } } } });
  const lens = { subagent_type: 'leo-lens', prompt: 'Lens: the auth paths at SHA', description: 'auth lens' };
  const before = { ...lens };
  await assert.rejects(hostRunsTask(hooks, lens),
    /^Error: \[leo routing\] native-profile-over-ceiling\. .*Review that area yourself rather than retrying it on a writable profile\.$/);
  assert.deepEqual(lens, before);
  const row = rows().at(-1);
  assert.deepEqual([row.decision, row.agent], ['block', 'leo-lens']);
  await assert.rejects(
    hostRunsTask(hooks, { subagent_type: 'leo-standard', prompt: 'Fix the parser', description: 'd' }),
    /native-profile-over-ceiling\. Do the work locally/
  );
  assert.equal(rows().at(-1).decision, 'block');
});

test('OpenCode leaves a compliant task untouched', async () => {
  const hooks = await opencode();
  const args = { subagent_type: 'explore', prompt: 'Look around', description: 'd' };
  const before = { ...args };
  await hostRunsTask(hooks, args);
  assert.deepEqual(args, before);
});
