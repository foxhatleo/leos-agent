/** Pi loads policy once per session; package.json's pi.skills is the single skill discovery path. */
import { pluginRoot, runPython } from './scripts/harness_bridge.js';

export default function (pi) {
  const root = pluginRoot(import.meta.url);
  // null: not yet rendered this session. '' records a failed or empty render,
  // so a broken payload costs one bounded spawn per session, not one per turn.
  let cached = null;
  pi.on('session_start', async () => { cached = null; });
  pi.on('before_agent_start', async (event) => {
    if (cached === null) {
      const result = await runPython(root, 'pi', 'emit_payload.py', [], { hook_event_name: 'SessionStart' });
      cached = result?.code === 0 ? result.stdout.trim() : '';
    }
    if (!cached) return undefined;
    const base = typeof event?.systemPrompt === 'string' ? event.systemPrompt : '';
    if (base.includes(cached)) return undefined;
    return { systemPrompt: base ? `${base}\n\n${cached}` : cached };
  });
}
