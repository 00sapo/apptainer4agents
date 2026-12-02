import { Type } from "typebox";
import { writeFileSync, renameSync, readFileSync, unlinkSync } from "node:fs";

const instructions = `You are running inside a Bubblewrap sandbox. Your home, the project, and /workspace are read-only. The container root filesystem is writable: install packages, tools, and dependencies there freely (for example with apt-get or npm). Changes to the container persist in its state directory. Temporary files and private pi state are writable. Before modifying real files, call request_write_access with an existing directory and a specific non-empty reason. Pi shows a TUI/RPC confirmation and the outside supervisor restarts only pi; do not ask the user to stop pi. Finish the current turn after requesting access. After restart check the approval result and retry; never assume access was granted. Writes to approved directories affect real files immediately. Call revoke_write_access to return a directory to read-only; overlapping grants are also removed. Sensitive home paths and files flagged by a startup Gitleaks scan are hidden, including through home/project aliases. Gitleaks scans UTF-8 non-binary regular files smaller than 500,000 bytes; larger/binary files, symlinks, known blocked folders and private a4a state are not scanned. Scanning is a snapshot, not continuous protection. If a hidden file is genuinely required, call request_read_access with its exact path and reason, wait for approval and restart, then retry. Do not bypass masks through aliases, copies or alternate paths. A write grant does not unhide sensitive paths; approved reads are read-only and do not expose other blocked descendants. Prefer SSH/GPG agent sockets instead of requesting private-key files. For Git, SSH and other authenticated tools, use the launching user's home configuration and credential files under /home/agent (also mounted at A4A_HOST_HOME), never /root's identity or credentials. Fakeroot/user namespaces may not map the host user's UID: do not assume sudo -u or switching to that UID works. Git uses GIT_CONFIG_GLOBAL; preserve it and the user's configured credential helpers. OpenSSH can resolve its home from the passwd database rather than HOME: use ssh -F /home/agent/.ssh/config when that file exists, and explicit UserKnownHostsFile and IdentityFile paths under /home/agent/.ssh as needed; for Git use a per-command GIT_SSH_COMMAND rather than modifying global config. Home remains read-only, so do not edit known_hosts or credentials without approval. Use SSH_AUTH_SOCK only when provided by explicit --ssh-agent forwarding. With --gpg-agent, preserve GNUPGHOME: it contains public keyrings and a connection to the host's restricted extra agent socket, not private keys. Do not start a replacement agent, copy private keys into the container, forward host command sockets, or attempt to bypass disabled forwarding. Agent access authorizes real authentication, signing or decryption; use it only for the user's task. Ask the user to handle any host-side pinentry or key-confirmation prompt.`;

export default function (pi: any) {
  let pending: any;
  let started = false;
  const readNotice = () => { try { const text = readFileSync("/run/a4a-pi/notice.txt", "utf8"); unlinkSync("/run/a4a-pi/notice.txt"); return text; } catch { return null; } };
  // One automatic turn after the supervisor's restart, never on ordinary launches.
  pi.on("session_start", (_event: any, ctx: any) => {
    if (started) return;
    const notice = readNotice();
    if (!notice) return;
    started = true;
    pi.sendMessage({
      customType: "a4a-permissions",
      content: `Pi restarted. Permissions have been updated now. ${notice} Continue the previous task without asking the user to restart pi.`,
      display: true,
    }, { triggerTurn: true, deliverAs: "followUp" });
  });
  pi.on("before_agent_start", async (event: any) => ({
    systemPrompt: event.systemPrompt + "\n\n" + instructions,
  }));
  // Publish only after the tool result and assistant turn have been saved.
  pi.on("agent_end", async (_event: any, ctx: any) => {
    if (!pending) return;
    writeFileSync("/run/a4a-pi/request.tmp", JSON.stringify({ ...pending, session: ctx.sessionManager.getSessionFile() }));
    renameSync("/run/a4a-pi/request.tmp", "/run/a4a-pi/request.json");
    pending = undefined;
  });
  pi.registerTool({
    name: "request_read_access",
    label: "Request sensitive file access",
    description: "Request read-only access to a hidden home file or directory. Requires a specific reason and user confirmation. End this turn after calling; Pi restarts automatically.",
    parameters: Type.Object({ directory: Type.String(), reason: Type.String({ minLength: 1 }) }),
    async execute(_id: string, params: { directory: string; reason: string }, _signal: unknown, _update: unknown, ctx: any) {
      if (typeof params.reason !== "string" || !params.reason.trim() || !ctx.sessionManager.getSessionFile() || !ctx.hasUI) {
        return { isError: true, content: [{ type: "text", text: "A reason, saved session and interactive confirmation are required." }], details: {} };
      }
      const approved = await ctx.ui.confirm("Expose sensitive files read-only?", `${params.directory}\n\nReason: ${params.reason.trim()}\n\nPi and its model may see secrets in this path. Access lasts for this session. Other blocked descendants stay hidden.`);
      if (!approved) return { isError: true, content: [{ type: "text", text: "The user denied read access. Do not retry without new user direction." }], details: {} };
      pending = { directory: params.directory, reason: params.reason.trim(), action: "read", approved: true };
      return { content: [{ type: "text", text: "Read access queued. End this turn now; the supervisor will restart Pi." }], details: {} };
    },
  });
  pi.registerTool({
    name: "revoke_write_access",
    label: "Revoke write access",
    description: "Return an existing directory to read-only. Removes overlapping grants and restarts pi after this turn. Does not undo previous writes.",
    parameters: Type.Object({ directory: Type.String(), reason: Type.String({ minLength: 1 }) }),
    async execute(_id: string, params: { directory: string; reason: string }, _signal: unknown, _update: unknown, ctx: any) {
      if (typeof params.reason !== "string" || !params.reason.trim() || !ctx.sessionManager.getSessionFile()) {
        return { isError: true, content: [{ type: "text", text: "A non-empty reason and saved session are required for revocation." }], details: {} };
      }
      pending = { directory: params.directory, reason: params.reason.trim(), action: "revoke" };
      return { content: [{ type: "text", text: "Revocation queued. End this turn so the supervisor can restart pi read-only." }], details: {} };
    },
  });
  pi.registerTool({
    name: "request_write_access",
    label: "Request write access",
    description: "Request permission to write an existing directory. Supply a specific non-empty reason. The supervisor stops and restarts pi automatically after this turn; do not ask the user to quit. End this turn after calling.",
    parameters: Type.Object({ directory: Type.String(), reason: Type.String({ minLength: 1 }) }),
    async execute(_id: string, params: { directory: string; reason: string }, _signal: unknown, _update: unknown, ctx: any) {
      if (typeof params.reason !== "string" || !params.reason.trim()) {
        return { isError: true, content: [{ type: "text", text: "A non-empty reason is required. Retry request_write_access with the directory and an explanation of the required writes. No permission request was made." }], details: {} };
      }
      if (!ctx.sessionManager.getSessionFile()) {
        return { isError: true, content: [{ type: "text", text: "Write requests require a saved session. Restart pi without --no-session." }], details: {} };
      }
      if (!ctx.hasUI) {
        return { isError: true, content: [{ type: "text", text: "Approval requires an interactive TUI or RPC client with UI support. No access was granted." }], details: {} };
      }
      const approved = await ctx.ui.confirm("Allow directory writes?", `${params.directory}\n\nReason: ${params.reason.trim()}\n\nWrites affect real files. Access lasts until pi exits or revokes it.`);
      if (!approved) {
        return { isError: true, content: [{ type: "text", text: "The user denied write access to this real directory. Do not retry without new user direction. You may still install software in the writable container filesystem." }], details: {} };
      }
      pending = { directory: params.directory, reason: params.reason.trim(), approved: true };
      return { content: [{ type: "text", text: "Request queued. End this turn now. The user approved. The supervisor will stop pi and resume the conversation automatically." }], details: {} };
    },
  });
}
