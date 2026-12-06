// OpenCode 2's plugin API as 2.x runs it: setup(ctx) registers portable skills.
import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import plugin from '../../index.js';

const root = resolve(import.meta.dirname, '../..');
const sandbox = mkdtempSync(join(tmpdir(), 'leo opencode2 '));
Object.assign(process.env, {
  LEOS_AGENT_ROOT: root,
  HOME: sandbox, CLAUDE_CONFIG_DIR: join(sandbox, 'claude'), CODEX_HOME: join(sandbox, 'codex'),
  HERMES_HOME: join(sandbox, 'hermes'), PI_CODING_AGENT_DIR: join(sandbox, 'pi'),
  OPENCODE_CONFIG_DIR: join(sandbox, 'opencode'), OPENCODE_CONFIG: join(sandbox, 'opencode.json'),
  XDG_CONFIG_HOME: join(sandbox, 'xdg'),
});
delete process.env.LEOS_AGENT_HARNESS;
test.after(() => rmSync(sandbox, { recursive: true, force: true }));

const load = async (existing = []) => {
  const hooks = {};
  const register = (domain) => async (name, callback) => {
    hooks[`${domain}.${name}`] = callback;
    return { dispose: async () => {} };
  };
  const skills = new Map(existing.map((skill) => [skill.id, skill]));
  const ctx = {
    location: { directory: sandbox },
    skill: { transform: async (callback) => {
      callback({ get: (id) => skills.get(id), add: (skill) => { skills.set(skill.id, skill); } });
      return { dispose: async () => {} };
    } },
    session: { hook: register('session') },
    tool: { hook: register('tool') },
  };
  await plugin.setup(ctx);
  return { hooks, skills };
};

test('one default export serves both plugin APIs', () => {
  assert.equal(plugin.id, 'leos-agent');
  assert.equal(typeof plugin.setup, 'function');
  assert.equal(typeof plugin.server, 'function');
});

test('setup registers portable skills and keeps one OpenCode already found under that id', async () => {
  const mine = { id: 'handoff', name: 'handoff', path: '/home/me/.config/opencode/skills/handoff/SKILL.md', content: 'mine' };
  const { hooks, skills } = await load([mine]);
  assert.deepEqual(hooks, {});
  assert.deepEqual([...skills.keys()].sort(),
    ['handoff', 'handon', 'review-blacklist', 'review-pr', 'review-usage', 'watch-review']);
  assert.equal(skills.get('handoff'), mine);
  const reviewPr = skills.get('review-pr');
  assert.equal(reviewPr.path, join(root, 'skills', 'review-pr', 'SKILL.md'));
  assert.equal(reviewPr.content.includes('<plugin-root>'), false);
  assert.equal(reviewPr.content.includes(root), true);
  assert.equal(reviewPr.autoinvoke, undefined);
  assert.equal(skills.get('watch-review').autoinvoke, false);
  assert.equal(skills.get('review-blacklist').autoinvoke, false);
});
