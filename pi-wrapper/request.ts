import { Type } from "typebox";
import { writeFileSync } from "node:fs";

export default function (pi: any) {
  pi.registerTool({
    name: "request_write_access",
    label: "Request write access",
    description: "Ask the user to allow writes to an existing directory. A specific, non-empty reason is required. Pi exits after this turn and restarts with the saved conversation. Never assume approval: retry the operation after restart. Grants last until the wrapper exits.",
    parameters: Type.Object({ directory: Type.String(), reason: Type.String({ minLength: 1, description: "Explain why writes to this directory are needed" }) }),
    async execute(_id: string, params: { directory: string; reason: string }, _signal: unknown, _update: unknown, ctx: any) {
      if (typeof params.reason !== "string" || !params.reason.trim()) {
        return {
          isError: true,
          content: [{ type: "text", text: "Write access was not requested: reason must be a non-empty explanation of why this directory needs write access. Retry request_write_access with directory and a specific reason. No permissions changed; pi will not restart." }],
          details: {},
        };
      }
      writeFileSync("/run/a4a-pi/request.json", JSON.stringify({ directory: params.directory, reason: params.reason.trim() }));
      ctx.shutdown();
      return { content: [{ type: "text", text: "Access requested. Stop work now; the supervisor will ask the user after pi exits. After restart, check access before continuing." }], details: {} };
    },
  });
}
