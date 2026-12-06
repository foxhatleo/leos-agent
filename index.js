/**
 * OpenCode adapter. One default export serves both plugin APIs: OpenCode 1
 * (1.4 and later) calls server() and OpenCode 2 calls setup(ctx). There is no
 * other export: an OpenCode 1 loader that walks every export would load a
 * second copy beside the default.
 */
import { guard, bounded, pluginRoot, runPython } from './scripts/harness_bridge.js';

const modelName = (model) => model?.providerID && (model?.modelID || model?.id)
  ? `${model.providerID}/${model.modelID || model.id}` : null;

const priceRefreshOff = () => process.env.LEOS_AGENT_PRICE_REFRESH === 'off'
  || process.env.EVAL_LEOS_AGENT_PRICE_REFRESH === 'off';

// OpenCode triggers the hook with `{ args }` and then executes its own `args`
// binding, so replacing output.args changes nothing. Edit that object in place
// and report whether it now holds exactly the corrected input.
const applyInPlace = (target, updated) => {
  if (!target || typeof target !== 'object' || !updated || typeof updated !== 'object') return false;
  try {
    for (const key of Object.keys(target)) if (!Object.hasOwn(updated, key)) delete target[key];
    Object.assign(target, updated);
  } catch { return false; }
  const keys = Object.keys(updated);
  return Object.keys(target).length === keys.length && keys.every((key) => Object.is(target[key], updated[key]));
};

// OpenCode 1: native agents carry models; task has no model field.
const server = async (ctx) => {
  const root = pluginRoot(import.meta.url);
  const directory = ctx?.directory || ctx?.worktree || process.cwd();
  const parents = new Map();
  let refreshStarted = false;
  return {
    event: async ({ event }) => {
      const info = event?.properties?.info;
      if (event?.type === 'message.updated' && info?.sessionID) {
        const model = modelName(info.model) || modelName(info);
        if (model) {
          parents.delete(info.sessionID);
          parents.set(info.sessionID, model);
          if (parents.size > 1024) parents.delete(parents.keys().next().value);
        }
      }
      if (event?.type === 'session.deleted' && info?.id) parents.delete(info.id);
      if (event?.type === 'session.created' && !refreshStarted && !priceRefreshOff()) {
        refreshStarted = true;
        void runPython(root, 'opencode', 'pricing.py', ['refresh'], {}, 55000, { unref: true });
      }
    },
    'tool.execute.before': async (input, output) => {
      if (input?.tool !== 'task' || !output?.args) return;
      const response = await bounded(Promise.resolve().then(() => ctx?.client?.app?.agents?.()));
      const native_profiles = {};
      for (const agent of Array.isArray(response?.data) ? response.data : []) {
        native_profiles[agent.name] = { model: modelName(agent.model) };
      }
      const result = await guard(root, 'opencode', {
        tool_name: input.tool, tool_input: output.args, session_id: input.sessionID,
        call_id: input.callID, cwd: directory, parent_model: parents.get(input.sessionID), native_profiles,
      });
      if (result.action === 'block') throw new Error(`[leo routing] ${result.reason}. ${result.retry || ''}`);
      if (result.action === 'correct' && result.updated_input && !applyInPlace(output.args, result.updated_input)) {
        // An unapplied correction would run the uncorrected task: block instead.
        const agent = result.updated_input.subagent_type;
        throw new Error(`[leo routing] correction-not-applied. Retry with ${
          typeof agent === 'string' ? `subagent_type=${JSON.stringify(agent)}` : 'the corrected task arguments'}.`);
      }
    },
  };
};

// A bounded map that keeps the most recently set keys.
const remember = (map, key, value) => {
  map.delete(key);
  map.set(key, value);
  if (map.size > 1024) map.delete(map.keys().next().value);
};

// OpenCode 2 does not load `instructions` entries, so the policy goes in
// through the context hook, and leo-install leaves the skills to this plugin
// there. The policy is rendered once per plugin process so the prompt prefix
// stays byte-identical. Hooks get one mutable event; a throw in
// execute.before fails the call with its message, and a replaced `input` is
// what runs.
const setup = async (ctx) => {
  const root = pluginRoot(import.meta.url);
  const directory = ctx?.location?.directory || process.cwd();
  const models = new Map(); // sessionID -> the model its latest request went to
  let policyPromise = null; // rendered once per plugin process; '' after a failed render
  let refreshStarted = false;

  const listed = await runPython(root, 'opencode', 'opencode_skills.py');
  let skills = [];
  try { skills = listed?.code === 0 ? JSON.parse(listed.stdout) : []; } catch { skills = []; }
  if (Array.isArray(skills) && skills.length && typeof ctx.skill?.transform === 'function') {
    await ctx.skill.transform((editor) => {
      for (const skill of skills) if (!editor.get(skill.id)) editor.add({ ...skill });
    });
  }
  await ctx.session.hook('context', async (event) => {
    const session = event?.sessionID;
    if (typeof session !== 'string') return;
    const model = modelName(event.model);
    if (model) remember(models, session, model);
    if (policyPromise === null) {
      policyPromise = runPython(root, 'opencode', 'emit_payload.py', [], {
        hook_event_name: 'SessionStart', session_id: session, cwd: directory,
      }).then((result) => (result?.code === 0 ? result.stdout.trim() : ''));
    }
    const policy = await policyPromise;
    if (!policy || !Array.isArray(event.system)) return;
    // Should a later OpenCode 2 load the rendered `instructions` copy, send it once.
    if (event.system.some((part) => typeof part?.text === 'string' && part.text.includes(policy))) return;
    event.system.push({ type: 'text', text: policy });
  });
  await ctx.tool.hook('execute.before', async (event) => {
    if (event?.tool !== 'subagent' || !event.input || typeof event.input !== 'object') return;
    const response = await bounded(Promise.resolve().then(() => ctx.agent.list()));
    const native_profiles = {};
    for (const agent of Array.isArray(response?.data) ? response.data : []) {
      if (typeof agent?.id === 'string') native_profiles[agent.id] = { model: modelName(agent.model) };
    }
    const result = await guard(root, 'opencode', {
      tool_name: event.tool, tool_input: event.input, session_id: event.sessionID, call_id: event.id,
      cwd: directory, parent_model: models.get(event.sessionID), native_profiles,
    });
    if (result.action === 'block') throw new Error(`[leo routing] ${result.reason}. ${result.retry || ''}`);
    if (result.action === 'correct' && result.updated_input && typeof result.updated_input === 'object') {
      event.input = result.updated_input;
    }
  });
  if (priceRefreshOff()) return undefined;
  const controller = new AbortController();
  void (async () => {
    try {
      for await (const event of ctx.event.subscribe({ signal: controller.signal })) {
        if (event?.type === 'session.created' && !refreshStarted) {
          refreshStarted = true;
          void runPython(root, 'opencode', 'pricing.py', ['refresh'], {}, 55000, { unref: true });
        }
      }
    } catch { /* the stream ends with the plugin */ }
  })();
  return () => controller.abort();
};

export default { id: 'leos-agent', setup, server };
