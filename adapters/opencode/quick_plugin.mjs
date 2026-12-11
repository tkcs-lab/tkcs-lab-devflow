// OpenCode v1.19.6. A thrown before-hook error prevents the tool from executing.
import net from "node:net";

const readOnly = new Set(["read", "glob", "grep", "skill"]);
const socketPath = process.env.TLD_QUICK_SOCKET;

function request(event) {
  return new Promise((resolve, reject) => {
    const socket = net.createConnection(socketPath);
    let response = "";
    const fail = () => {
      socket.destroy();
      reject(new Error("tld quick guard unavailable"));
    };
    socket.setTimeout(20_000, fail);
    socket.on("error", fail);
    socket.on("connect", () => socket.end(JSON.stringify(event) + "\n"));
    socket.on("data", (chunk) => {
      response += chunk;
      if (response.length > 16_384) fail();
    });
    socket.on("close", () => {
      try {
        const decision = JSON.parse(response);
        if (decision.verdict === "allow") resolve();
        else reject(new Error(typeof decision.reason === "string" ? decision.reason : "tld quick guard denied"));
      } catch {
        fail();
      }
    });
  });
}

export const QuickGuard = async () => {
  if (!socketPath) throw new Error("tld quick guard socket is missing");
  return {
    "tool.execute.before": async (input, output) => {
      if (!readOnly.has(input.tool)) {
        await request({ phase: "before", tool: input.tool, session: input.sessionID,
                        call: input.callID, args: output.args });
      }
    },
    "tool.execute.after": async (input, output) => {
      if (input.tool === "question") {
        await request({ phase: "after", tool: input.tool, session: input.sessionID,
                        call: input.callID, answers: output.metadata?.answers });
      }
    },
  };
};
