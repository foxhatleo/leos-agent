/**
 * Claude Code mod: applies the shared routing decision at agent.spawn.
 */

const DEFAULT_RETRY = 'Retry with an explicit model within the parent price ceiling.';
const GUARD_TIMEOUT_MS = 10000;
const BREADCRUMB_TIMEOUT_MS = 3000;
const SPAWN_FLOOR = [2, 1, 289];

/** Whether this Claude Code build raises agent.spawn for every spawn the command guard sees. */
export function coversEverySpawn(version) {
  const match = /^(\d+)\.(\d+)\.(\d+)(?:-([^+]+))?(?:\+.*)?$/.exec(String(version ?? '').trim());
  if (!match) return false;
  const parts = [Number(match[1]), Number(match[2]), Number(match[3])];
  for (let i = 0; i < 3; i += 1) if (parts[i] !== SPAWN_FLOOR[i]) return parts[i] > SPAWN_FLOOR[i];
  return !match[4];
}

/** The PreToolUse-shaped event dispatch_guard.py --json reads. */
export function guardEvent(e, session) {
  const toolInput = { subagent_type: e.subagentType, prompt: e.prompt, description: e.description };
  if (typeof e.model === 'string' && e.model) toolInput.model = e.model;
  const event = {
    hook_event_name: 'PreToolUse',
    tool_name: 'Agent',
    tool_input: toolInput,
    tool_use_id: e.tool_use_id,
    parent_model: e.parentModel,
    session_id: session.id,
    cwd: session.cwd,
  };
  const agentId = e.agent_id ?? e.agentId ?? e.parentAgentId;
  if (typeof agentId === 'string' && agentId) event.agent_id = agentId;
  const transcriptPath = e.transcript_path ?? e.transcriptPath;
  if (typeof transcriptPath === 'string' && transcriptPath) event.transcript_path = transcriptPath;
  return event;
}

/** The Agent tool error the model reads; the same text dispatch_guard.render_block prints. */
export function blockText(result) {
  return `[leo routing] BLOCKED: ${result?.reason ?? 'model choice required'}. ${result?.retry ?? DEFAULT_RETRY}`;
}

export function answerFor(e, result) {
  if (result?.action === 'block') return { deny: blockText(result) };
  const updated = result?.action === 'correct' ? result.updated_input : undefined;
  if (!updated || typeof updated !== 'object') return {};
  const { model } = updated;
  if (typeof model === 'string' && model && model !== e.model) return { model };
  if (model === undefined && e.model !== undefined) return { model: undefined };
  return {};
}

/** Spawns the routing policy covers: the model's own Agent calls and teammates. */
export function routable(e, origin) {
  // A fork inherits the parent and ignores `model`; a resumed agent keeps the
  // model it started on; a workflow agent's content cannot be rewritten; another plugin's own $.agent.spawn was never routed.
  return !e.fork && !e.workflow && !e.resume && origin?.plugin === 'engine';
}

async function decide($, e, extraArgs = []) {
  const [id, cwd] = await Promise.all([$.session.id(), $.session.cwd()]);
  const run = await $.process.run(['python3', `${$.plugin.root}/scripts/dispatch_guard.py`, '--json', ...extraArgs], {
    env: { LEOS_AGENT_HARNESS: 'claude' },
    stdin: JSON.stringify(guardEvent(e, { id, cwd })),
    timeoutMs: GUARD_TIMEOUT_MS,
  });
  if (run.exitCode !== 0) {
    const error = new Error(`dispatch guard exited ${run.exitCode}`);
    error.name = 'GuardExit';
    throw error;
  }
  return JSON.parse(run.stdout);
}

/**
 * A spawn let through undecided must not pass unseen: write the guard's error
 * row, best effort, and hand later dispatches back to the command guard.
 */
async function standDown($, error) {
  try {
    await $.env.set('LEOS_AGENT_CLAUDE_SPAWN_MOD', undefined);
  } catch {
    // The command guard stays out; the error row below still records the failure.
  }
  try {
    const type = typeof error?.name === 'string' && error.name ? error.name : 'other';
    await $.process.run(['python3', `${$.plugin.root}/scripts/dispatch_guard.py`, '--spawn-mod-failed', type], {
      env: { LEOS_AGENT_HARNESS: 'claude' }, stdin: '', timeoutMs: BREADCRUMB_TIMEOUT_MS,
    });
  } catch {
    // Python itself is unavailable; the debug line is all there is.
  }
}

/** @type {import('claude-code').Register} */
export const register = (on) => {
  let armed = false;
  let stoodDown = false;

  on('session.start', async ($, e, next) => {
    let live = false;
    try {
      const { version, base } = await $.session.version();
      live = coversEverySpawn(base ?? version);
    } catch {
      // An unknown build keeps the PreToolUse command guard in charge.
    }
    armed = live;
    stoodDown = false;
    try {
      await $.env.set('LEOS_AGENT_CLAUDE_SPAWN_MOD', live ? $.plugin.root : undefined);
    } catch {
      armed = false;
    }
    return next(e);
  });

  on('agent.spawn', async ($, e, next) => {
    if (!routable(e, next.origin)) return next(e);
    let answer = {};
    try {
      const marker = await $.env.get('LEOS_AGENT_CLAUDE_SPAWN_MOD');
      const isSiblingAfterStandDown = marker !== $.plugin.root && armed && stoodDown;
      if (marker !== $.plugin.root && !isSiblingAfterStandDown) return next(e);
      const decision = await decide($, e, isSiblingAfterStandDown ? ['--if-unseen'] : []);
      if (decision?.reason === 'already-decided') return next(e);
      answer = answerFor(e, decision);
    } catch (error) {
      stoodDown = true;
      $.ui.log(`routing bridge failed; spawn allowed without a price check: ${error?.message ?? error}`, { to: 'debug' });
      await standDown($, error);
    }
    if (answer.deny) return { deny: answer.deny };
    return next(Object.hasOwn(answer, 'model') ? { ...e, model: answer.model } : e);
  });
};
