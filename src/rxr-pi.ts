// rxr: tells rxr which Pi session runs in this Rex pane, so that after a Rex Server restart
// the pane's new shell can offer `pi --session <id>`. Installed by rxr's install.py (which
// fills in the path below) as <Pi agent dir>/extensions/rxr.ts; `install.py uninstall`
// removes it. Only the interactive UI with a saved session is reported: not --print, json,
// rpc or --no-session runs.
import { spawn } from "node:child_process";

const RXR_CORE = "@RXR_CORE@";

// Run `rxr-core hook pi <event>` with the session on stdin. Its parent is this process,
// which is how rxr-core finds the pane's shell above Pi. Settles when it exits (at most a
// few seconds); never throws.
function report(event: string, sid: string, cwd: string): Promise<void> {
  return new Promise((done) => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const finish = () => {
      if (timer) clearTimeout(timer);
      done();
    };
    try {
      const child = spawn(RXR_CORE, ["hook", "pi", event], { stdio: ["pipe", "ignore", "ignore"] });
      // Only exit releases the queue. A timed-out report must not write after its successor.
      timer = setTimeout(() => child.kill("SIGKILL"), 3000);
      timer.unref?.();
      child.on("error", finish);
      child.on("exit", finish);
      child.stdin.on("error", () => {});
      child.stdin.end(JSON.stringify({ session_id: sid, cwd }));
    } catch {
      finish();
    }
  });
}

// Reports one at a time, in order: each rxr-core run reads and rewrites the pane's record,
// so two at once could finish the wrong way round. A report waits for the one before it.
// Of the starts waiting since the last end, only the newest is sent, and not if it is the
// one sent last; an end is always sent. The promise settles when nothing is left to send.
function reporter(): (event: string, sid: string, cwd: string) => Promise<void> {
  let queue: string[][] = [];
  let last = "";
  let busy: Promise<void> | undefined;
  const drain = async () => {
    for (let item = queue.shift(); item; item = queue.shift()) {
      const key = JSON.stringify(item);
      if (item[0] === "start" && key === last) continue;
      last = key;
      await report(item[0], item[1], item[2]);
    }
    busy = undefined;
  };
  return (event, sid, cwd) => {
    if (event === "start") while (queue.length && queue[queue.length - 1][0] === "start") queue.pop();
    queue.push([event, sid, cwd]);
    if (!busy) busy = drain();
    return busy;
  };
}

function session(ctx: any): { sid: string; cwd: string } | undefined {
  try {
    const sm = ctx.sessionManager;
    if (ctx.mode !== "tui" || !sm.getSessionFile()) return undefined;
    const sid = sm.getSessionId();
    const cwd = sm.getCwd();
    return typeof sid === "string" && typeof cwd === "string" ? { sid, cwd } : undefined;
  } catch {
    return undefined; // an API of another shape: report nothing
  }
}

export default function (pi: any) {
  if (!process.env.REX_BLOCK) return; // not in a Rex pane: nothing to tell
  const send = reporter();
  try {
    pi.on("session_start", (_event: any, ctx: any) => {
      const s = session(ctx);
      if (s) void send("start", s.sid, s.cwd); // Pi does not wait for it
    });
    pi.on("session_shutdown", async (event: any, ctx: any) => {
      const s = session(ctx);
      // new / resume / fork / reload: the same process goes on, and its next session_start
      // moves the pane's row to that session
      if (s && event?.reason === "quit") await send("end", s.sid, s.cwd);
    });
  } catch {}
}
