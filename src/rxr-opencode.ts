// rxr: tells rxr which opencode session the TUI in this Rex pane shows, so that after a Rex
// Server restart the pane's new shell can offer `opencode -s <id>`. Supports opencode 1.x
// (`tui`, loaded via `~/.local/share/rxr/rxr-opencode.ts` in tui.json) and opencode 2.x
// (`setup`, auto-discovered from `$OPENCODE_CONFIG_DIR/plugins/rxr/tui.ts`); `install.py`
// writes both with the installed `rxr-core` path filled in, and `install.py uninstall` takes
// them back. A TUI plugin because the TUI is the process in the pane: server plugins run
// elsewhere. In 2.x, cwd prefers the session's `location.directory` (which may differ from
// `process.cwd()` when switching sessions in one TUI) and falls back to `process.cwd()`.
import { spawn } from "node:child_process";

const RXR_CORE = "@RXR_CORE@";

// Run `rxr-core hook opencode <event>` with the session on stdin. Its parent is this
// process, which is how rxr-core finds the pane's shell above opencode. Settles when it
// exits (at most a few seconds); never throws.
function report(event: string, sid: string, cwd: string): Promise<void> {
  return new Promise((done) => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const finish = () => {
      if (timer) clearTimeout(timer);
      done();
    };
    try {
      const child = spawn(RXR_CORE, ["hook", "opencode", event], { stdio: ["pipe", "ignore", "ignore"] });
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

// Report the session shown() gives, from the directory cwdOf() gives for it. No event says
// the route changed: look once a second (getters, nothing else). Returns how to stop: the
// looking ends and the session last reported gets its end report.
function follow(shown: () => string | undefined, cwdOf: (sid: string) => string): () => Promise<void> {
  const send = reporter();
  let current: string | undefined;
  let cwd = "";
  const check = () => {
    const sid = shown();
    if (!sid || sid === current) return;
    current = sid;
    cwd = cwdOf(sid);
    void send("start", sid, cwd);
  };
  check();
  const timer = setInterval(check, 1000);
  timer.unref?.();
  return async () => {
    clearInterval(timer);
    try {
      if (current) await send("end", current, cwd);
    } catch {}
  };
}

export default {
  id: "rxr",
  // Both entry points never throw, whatever shape the TUI's API has: a missing or changed part
  // only means nothing is reported.
  // opencode 1.x. The TUI's directory is where `opencode -s <id>` finds the session again.
  tui: async (api: any) => {
    if (!process.env.REX_BLOCK) return; // not in a Rex pane: nothing to tell
    // The session the TUI shows; for a sub-agent's session, the session it belongs to.
    const shown = (): string | undefined => {
      try {
        const route = api.route.current;
        let id = route && route.name === "session" && route.params ? route.params.sessionID : undefined;
        for (let n = 0; typeof id === "string" && n < 20; n++) {
          const parent = api.state.session.get(id)?.parentID;
          if (typeof parent !== "string" || !parent) break;
          id = parent;
        }
        return typeof id === "string" ? id : undefined;
      } catch {
        return undefined;
      }
    };
    // First the way to stop: without it, never start looking.
    let stop: (() => Promise<void>) | undefined;
    try {
      api.lifecycle.onDispose(async () => {
        await stop?.();
      });
    } catch {
      return;
    }
    stop = follow(shown, () => process.cwd());
  },
  // opencode 2.x. Does not wait for a report, so the TUI starts at once; the cleanup it
  // returns waits for the end report.
  setup: (context: any) => {
    if (!process.env.REX_BLOCK) return; // not in a Rex pane: nothing to tell
    if (typeof context?.ui?.router?.current !== "function") return;
    // The active root session shown by the TUI.
    const shown = (): string | undefined => {
      try {
        const route = context.ui.router.current();
        let id = route && route.type === "session" ? route.sessionID : undefined;
        if (typeof id !== "string" || !id) return undefined;
        try {
          const root = context.data?.session?.root?.(id);
          if (typeof root === "string" && root) id = root;
        } catch {}
        return id;
      } catch {
        return undefined;
      }
    };
    // A 2.x session keeps its project directory in `location.directory`, which can differ
    // from process.cwd() when one TUI switches sessions; process.cwd() when it has none.
    const cwdOf = (sid: string): string => {
      try {
        const dir = context.data?.session?.get?.(sid)?.location?.directory;
        if (typeof dir === "string" && dir.startsWith("/")) return dir;
      } catch {}
      return process.cwd();
    };
    return follow(shown, cwdOf);
  },
};
