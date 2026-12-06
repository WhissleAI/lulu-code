/**
 * Lulu·Arc for OpenCode: the same local intelligence the Claude Code hooks give (Arc intent + entities, checklist
 * verified at idle, entity ledger, code pointers, a director that learns how you work), through OpenCode's plugin
 * hooks. All logic lives in Python (`lulu-arc hook <name>`); this file only forwards events and injects context.
 *
 *   chat.message                       user text -> `lulu-arc hook prompt`  -> context kept for this session
 *   experimental.chat.system.transform the session's latest Arc context is appended to the system prompt
 *   tool.execute.after                 tool call -> `lulu-arc hook post-tool` (checklist evidence, ledger)
 *   event session.created              `lulu-arc hook session-start` (server up, index refresh, recall)
 *   event session.idle                 `lulu-arc hook stop`: asks with no evidence -> one follow-up prompt
 *                                      (LULU_OPENCODE_STOP=prompt, default) or nothing (=off)
 *
 * Install: `./setup.sh --opencode` copies this file to ~/.config/opencode/plugin/ with the lulu-arc path filled in.
 * Fails open: if lulu-arc is missing or slow (> 2 s), OpenCode carries on unchanged.
 */
import type { Plugin } from "@opencode-ai/plugin"

const BIN = process.env.LULU_ARC_BIN || "__LULU_ARC_BIN__"
const STOP_MODE = (process.env.LULU_OPENCODE_STOP || "prompt").toLowerCase()
const TOOL_NAMES: Record<string, string> = {
  edit: "Edit", write: "Write", patch: "Edit", multiedit: "MultiEdit", bash: "Bash", read: "Read",
  grep: "Grep", glob: "Glob", list: "Glob", task: "Task", webfetch: "WebFetch", todowrite: "TodoWrite",
}

type Json = Record<string, any>

async function hook(name: string, input: Json, timeoutMs = 2000): Promise<Json> {
  const bin = BIN.startsWith("__") ? "lulu-arc" : BIN
  try {
    const proc = Bun.spawn([bin, "hook", name, "--client", "opencode"], {
      stdin: new Blob([JSON.stringify(input)]), stdout: "pipe", stderr: "ignore",
    })
    const timer = setTimeout(() => proc.kill(), timeoutMs)
    const text = await new Response(proc.stdout).text()
    clearTimeout(timer)
    return text.trim() ? JSON.parse(text) : {}
  } catch {
    return {}
  }
}

function toolInput(args: Json): Json {
  const a = { ...(args || {}) }
  if (a.filePath && !a.file_path) a.file_path = a.filePath
  if (a.oldString && !a.old_string) a.old_string = a.oldString
  if (a.newString && !a.new_string) a.new_string = a.newString
  return a
}

export const LuluArc: Plugin = async ({ client, directory }) => {
  const context = new Map<string, string>()

  return {
    "chat.message": async (input, output) => {
      const text = (output.parts || [])
        .filter((p: any) => p.type === "text" && !p.synthetic && !p.ignored)
        .map((p: any) => p.text)
        .join("\n")
        .trim()
      if (!text) return
      const out = await hook("prompt", { prompt: text, session_id: input.sessionID, cwd: directory })
      if (out.context) context.set(input.sessionID, out.context)
      else context.delete(input.sessionID)
    },

    "experimental.chat.system.transform": async (input, output) => {
      const ctx = input.sessionID ? context.get(input.sessionID) : undefined
      if (ctx) output.system.push(ctx)
    },

    "tool.execute.after": async (input, output) => {
      await hook("post-tool", {
        session_id: input.sessionID, cwd: directory,
        tool_name: TOOL_NAMES[input.tool?.toLowerCase()] || input.tool,
        tool_input: toolInput(input.args),
        tool_response: { output: (output.output || "").slice(-4000), metadata: output.metadata },
      }, 1500)
    },

    event: async ({ event }) => {
      const props: any = (event as any).properties || {}
      const sessionID: string | undefined = props.sessionID || props.info?.id
      if (!sessionID) return
      if (event.type === "session.created") {
        const out = await hook("session-start", { session_id: sessionID, cwd: directory })
        if (out.context) context.set(sessionID, out.context)
      } else if (event.type === "session.idle") {
        const out = await hook("stop", { session_id: sessionID, cwd: directory, stop_hook_active: false })
        if (out.block && STOP_MODE === "prompt") {
          try {
            await client.session.prompt({ path: { id: sessionID }, body: { parts: [{ type: "text", text: out.block }] } })
          } catch {}
        }
      }
    },
  }
}

export default LuluArc
