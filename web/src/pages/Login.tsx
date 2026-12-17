import { useState, type FormEvent } from "react";
import { Navigate } from "react-router-dom";
import { api, ApiError } from "../api";
import { useAuth } from "../auth";
import type { User } from "../types";

export function Login() {
  const { user, setUser, refresh } = useAuth();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [useRecovery, setUseRecovery] = useState(false);
  const [needCode, setNeedCode] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (user) return <Navigate to="/" replace />;

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const body: Record<string, string> = { username, password };
      if (needCode) body[useRecovery ? "recovery_code" : "totp_code"] = code;
      const data = await api.post<{ user: User }>("/v1/auth/login", body);
      setUser(data.user);
      refresh();
    } catch (err) {
      if (err instanceof ApiError && err.code === "TOTP_REQUIRED") {
        setNeedCode(true);
      } else if (err instanceof ApiError && err.code === "RATE_LIMITED") {
        setError(`Too many attempts. Try again in ${err.retryAfter ?? 60} seconds.`);
      } else {
        setError(err instanceof Error ? err.message : String(err));
        if (needCode) setCode("");
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="center-page">
      <form className="card" onSubmit={submit} aria-label="Sign in">
        <div className="row" style={{ marginBottom: 16 }}>
          <img src="/icons/icon.svg" alt="" width={36} height={36} />
          <h1>TeraOps</h1>
        </div>
        {!needCode ? (
          <>
            <label className="field">
              <span>Username</span>
              <input autoComplete="username" autoCapitalize="none" value={username}
                onChange={(e) => setUsername(e.target.value)} required />
            </label>
            <label className="field">
              <span>Password</span>
              <input type="password" autoComplete="current-password" value={password}
                onChange={(e) => setPassword(e.target.value)} required />
            </label>
          </>
        ) : (
          <>
            <p className="muted">
              {useRecovery ? "Enter one of your recovery codes." : "Enter the 6-digit code from your authenticator app."}
            </p>
            <label className="field">
              <span>{useRecovery ? "Recovery code" : "Two-factor code"}</span>
              <input autoFocus autoComplete="one-time-code" inputMode={useRecovery ? "text" : "numeric"}
                value={code} onChange={(e) => setCode(e.target.value)} required />
            </label>
            <button type="button" className="btn ghost small" onClick={() => { setUseRecovery((v) => !v); setCode(""); }}>
              {useRecovery ? "Use an authenticator code" : "Use a recovery code"}
            </button>
          </>
        )}
        {error && <div className="error-box" role="alert" style={{ marginTop: 12 }}>{error}</div>}
        <button className="btn primary block" style={{ marginTop: 16 }} disabled={busy}>
          {busy ? "Signing in…" : needCode ? "Verify" : "Continue"}
        </button>
      </form>
    </div>
  );
}
