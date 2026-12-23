import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import type { Command } from "../types";

/** What an action dialog sent: the commands to follow until they finish. */
export interface ActionOutcome {
  message?: string;
  commands: { id: string; label?: string }[];
  /** Shutdown or reboot: "sent" is a final answer, because the machine may go down before it reports. */
  goingDown?: boolean;
}

export function isOutcome(value: unknown): value is ActionOutcome {
  return typeof value === "object" && value !== null && Array.isArray((value as ActionOutcome).commands);
}

const FINAL = new Set(["dry_run", "succeeded", "failed", "rejected", "no_result"]);

/** The exact command lines of a dry-run, from the agent's "would run: a ; b" message or its step list. */
export function wouldRun(cmd: Command): string[] {
  const steps = cmd.result?.details?.steps;
  if (Array.isArray(steps) && steps.length > 0) {
    return steps.map((s) => String(s).replace(/^would run:\s*/, ""));
  }
  // The first line holds the commands; later lines are notes such as the pre-flight checks.
  const message = (cmd.result?.message ?? "").split("\n")[0];
  const at = message.indexOf("would run:");
  const text = at >= 0 ? message.slice(at + "would run:".length) : message;
  return text.split(/\s;\s|;\s/).map((s) => s.trim()).filter(Boolean);
}

type Line = { tone: "info" | "good" | "critical" | "neutral"; text: string; lines?: string[] };

/** Lines after the first of a result message: a failed step's last output lines, or the pre-flight checks. */
export function messageDetail(message: string | undefined): { head: string; rest: string[] } {
  const [head, ...rest] = (message ?? "").split("\n");
  return { head, rest: rest.filter((l) => l.trim() !== "") };
}

function describe(cmd: Command | null, timedOut: boolean, goingDown: boolean): Line {
  if (!cmd) return { tone: "neutral", text: timedOut ? "no result yet — see Audit log" : "sending…" };
  switch (cmd.status) {
    case "dry_run": {
      const checks = typeof cmd.result?.details?.checks === "string" ? [cmd.result.details.checks as string]
        : messageDetail(cmd.result?.message).rest;
      return { tone: "info", text: "dry-run", lines: [...wouldRun(cmd).map((l) => `would run: ${l}`), ...checks] };
    }
    case "succeeded":
      return { tone: "good", text: cmd.result?.message ? `success: ${cmd.result.message}` : "success" };
    case "failed":
    case "rejected": {
      // "install security updates failed: exit status 100" plus the step's last output lines.
      const { head, rest } = messageDetail(cmd.result?.message);
      return { tone: "critical", text: `failed: ${head || cmd.status}`, lines: rest };
    }
    case "no_result":
      return { tone: "neutral", text: "no result from the device — see Audit log" };
    default:
      if (goingDown && (cmd.status === "sent" || timedOut)) return { tone: "info", text: "sent, machine going down" };
      return { tone: "neutral", text: timedOut ? "no result yet — see Audit log" : "sent — waiting for the device…" };
  }
}

function CommandResult({ id, label, goingDown, pollMs, timeoutMs }: {
  id: string; label?: string; goingDown: boolean; pollMs: number; timeoutMs: number;
}) {
  const [cmd, setCmd] = useState<Command | null>(null);
  const [timedOut, setTimedOut] = useState(false);

  useEffect(() => {
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const deadline = Date.now() + timeoutMs;
    async function poll() {
      try {
        const c = await api.get<Command>(`/v1/commands/${id}`);
        if (stopped) return;
        setCmd(c);
        if (FINAL.has(c.status)) return;
      } catch {
        // Keep trying until the deadline; a transient error is not a result.
      }
      if (stopped) return;
      if (Date.now() >= deadline) {
        setTimedOut(true);
        return;
      }
      timer = setTimeout(poll, pollMs);
    }
    void poll();
    return () => {
      stopped = true;
      if (timer) clearTimeout(timer);
    };
  }, [id, pollMs, timeoutMs]);

  const line = describe(cmd, timedOut, goingDown);
  const final = (cmd && FINAL.has(cmd.status)) || timedOut || line.text === "sent, machine going down";
  return (
    <li className="command-result" data-final={final ? "true" : "false"}>
      {label && <strong>{label}: </strong>}
      <span className={`badge ${line.tone}`}>{line.text}</span>
      {line.lines && line.lines.length > 0 && (
        <pre className="cmd">{line.lines.join("\n")}</pre>
      )}
      {line.text.includes("Audit log") && <> <Link to="/audit">Open Audit log</Link></>}
    </li>
  );
}

/** Follows each command for up to `timeoutMs` and shows its final state. */
export function CommandResults({ outcome, pollMs = 1000, timeoutMs = 15000 }: {
  outcome: ActionOutcome; pollMs?: number; timeoutMs?: number;
}) {
  return (
    <div role="status" aria-live="polite">
      {outcome.message && <p className="small">{outcome.message}</p>}
      <ul className="command-results">
        {outcome.commands.map((c) => (
          <CommandResult key={c.id} id={c.id} label={outcome.commands.length > 1 ? c.label : undefined}
            goingDown={!!outcome.goingDown} pollMs={pollMs} timeoutMs={timeoutMs} />
        ))}
      </ul>
    </div>
  );
}
