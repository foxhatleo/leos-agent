/**
 * OpenCode adapter. One default export serves both plugin APIs: OpenCode 1
 * (1.4 and later) calls server() and OpenCode 2 calls setup(ctx). There is no
 * other export: an OpenCode 1 loader that walks every export would load a
 * second copy beside the default.
 */
import { execFile } from 'node:child_process';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const pluginRoot = (metaUrl) => resolve(dirname(fileURLToPath(metaUrl)));

const runPython = (root, script, args = [], timeout = 10000) => new Promise((done) => {
  const proc = execFile('python3', [join(root, 'scripts', script), ...args], {
    timeout,
    maxBuffer: 2 * 1024 * 1024,
    env: { ...process.env, LEOS_AGENT_HARNESS: 'opencode', LEOS_AGENT_ROOT: root },
  }, (err, stdout, stderr) => done({
    code: typeof err?.code === 'number' ? err.code : err ? 1 : 0,
    stdout: stdout || '',
    stderr: stderr || '',
  }));
  proc.stdin?.end();
});

// OpenCode 1 registers commands and skills via leo-install.py; no runtime hooks.
const server = async () => ({});

// OpenCode 2: register portable skills through ctx.skill.transform, keeping any
// copy OpenCode already discovered under that id so user-edited skills win.
const setup = async (ctx) => {
  const root = pluginRoot(import.meta.url);
  const listed = await runPython(root, 'opencode_skills.py');
  let skills = [];
  try { skills = listed?.code === 0 ? JSON.parse(listed.stdout) : []; } catch { skills = []; }
  if (Array.isArray(skills) && skills.length && typeof ctx.skill?.transform === 'function') {
    await ctx.skill.transform((editor) => {
      for (const skill of skills) if (!editor.get(skill.id)) editor.add({ ...skill });
    });
  }
  return undefined;
};

export default { id: 'leos-agent', setup, server };
