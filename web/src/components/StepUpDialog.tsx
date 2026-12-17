import { useState, type FormEvent, type ReactNode } from "react";
import { ApiError, stepUp } from "../api";
import { Modal } from "./Modal";

interface Props {
  title: string;
  /** Plain-language warning shown before the user confirms. */
  warning: ReactNode;
  action: string;
  target: string;
  confirmLabel: string;
  danger?: boolean;
  dryRun?: boolean;
  /** Runs with a fresh single-use step-up token. Return a message to show, or throw. */
  onConfirmed: (stepUpToken: string) => Promise<string | void>;
  onClose: () => void;
  children?: ReactNode;
}

/** Confirmation dialog for sensitive actions: warning, then password + a fresh two-factor code. */
export function StepUpDialog({ title, warning, action, target, confirmLabel, danger, dryRun, onConfirmed, onClose, children }: Props) {
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const token = await stepUp(password, code, action, target);
      const message = await onConfirmed(token);
      setDone(message || "Request sent.");
      setPassword("");
      setCode("");
    } catch (err) {
      if (err instanceof ApiError && err.code === "RATE_LIMITED") {
        setError(`Too many attempts. Try again in ${err.retryAfter ?? 60} seconds.`);
      } else {
        setError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      setBusy(false);
    }
  }

  if (done) {
    return (
      <Modal title={title} onClose={onClose}>
        <div className="info-box" role="status">{done}</div>
        <div className="actions">
          <button className="btn primary" onClick={onClose}>Close</button>
        </div>
      </Modal>
    );
  }

  return (
    <Modal title={title} onClose={onClose}>
      <form onSubmit={submit}>
        <div className={danger ? "warn-box" : "info-box"} role="note">{warning}</div>
        {dryRun && (
          <p className="small muted">
            This device runs in dry-run mode: the agent will only log what it would do.
          </p>
        )}
        {children}
        <p className="small muted">Confirm with your password and a new code from your authenticator app.</p>
        <label className="field">
          <span>Password</span>
          <input type="password" autoComplete="current-password" value={password}
            onChange={(e) => setPassword(e.target.value)} required />
        </label>
        <label className="field">
          <span>Two-factor code</span>
          <input inputMode="numeric" autoComplete="one-time-code" pattern="[0-9 ]{6,7}" maxLength={7}
            value={code} onChange={(e) => setCode(e.target.value)} required />
        </label>
        {error && <div className="error-box" role="alert">{error}</div>}
        <div className="actions">
          <button type="button" className="btn ghost" onClick={onClose}>Cancel</button>
          <button type="submit" className={danger ? "btn danger" : "btn primary"} disabled={busy}>
            {busy ? "Confirming…" : confirmLabel}
          </button>
        </div>
      </form>
    </Modal>
  );
}
