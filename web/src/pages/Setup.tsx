import { useEffect, useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import QRCode from "qrcode";
import { api } from "../api";
import { useAuth } from "../auth";
import type { User } from "../types";

interface Status {
  setup_required: boolean;
  allowed_here: boolean;
  /** An admin account exists but its TOTP was never confirmed (interrupted or expired enrolment). */
  enrolment_pending?: boolean;
  pending_username?: string | null;
  enrolment_expired?: boolean | null;
}

/** The browser's IANA time zone, or UTC when it cannot be read. */
export function browserTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}

interface Start {
  enrolment_token: string;
  totp_secret: string;
  otpauth_uri: string;
  expires_at?: string;
}

/** First run: create the admin, enrol TOTP, show the recovery codes once. */
export function Setup() {
  const navigate = useNavigate();
  const { setUser, refresh } = useAuth();
  const [status, setStatus] = useState<Status | null>(null);
  const [step, setStep] = useState<"account" | "totp" | "codes">("account");
  const [username, setUsername] = useState("admin");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [timezone, setTimezone] = useState(browserTimeZone);
  const [start, setStart] = useState<Start | null>(null);
  const [qr, setQr] = useState<string>("");
  const [code, setCode] = useState("");
  const [codes, setCodes] = useState<string[]>([]);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [pendingUser, setPendingUser] = useState<User | null>(null);

  const [restart, setRestart] = useState(false);

  useEffect(() => {
    api.get<Status>("/v1/setup/status").then((st) => {
      setStatus(st);
      if (st.enrolment_pending) {
        setRestart(true);
        if (st.pending_username) setUsername(st.pending_username);
      }
    }).catch((e) => setError(e.message));
  }, []);

  useEffect(() => {
    if (start) QRCode.toDataURL(start.otpauth_uri, { margin: 1, width: 200 }).then(setQr);
  }, [start]);

  async function submitAccount(e: FormEvent) {
    e.preventDefault();
    setError(null);
    if (password !== confirm) {
      setError("The passwords do not match.");
      return;
    }
    setBusy(true);
    try {
      const path = restart ? "/v1/setup/restart-enrolment" : "/v1/setup/start";
      setStart(await api.post<Start>(path, { username: username.trim().toLowerCase(), password }));
      setCode("");
      setStep("totp");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  async function submitCode(e: FormEvent) {
    e.preventDefault();
    if (!start) return;
    setBusy(true);
    setError(null);
    try {
      const data = await api.post<{ user: User; recovery_codes: string[] }>("/v1/setup/complete", {
        enrolment_token: start.enrolment_token,
        totp_code: code,
        timezone: timezone.trim() || "UTC",
      });
      setCodes(data.recovery_codes);
      setRestart(false);
      setPendingUser(data.user);
      setStep("codes");
      setPassword("");
      setConfirm("");
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      // The window passed (or another tab restarted it): go back to the account step to restart it.
      if (/expired|restarted|no longer exists/i.test(message)) {
        setRestart(true);
        setStep("account");
      }
      setError(message);
    } finally {
      setBusy(false);
    }
  }

  function finish() {
    setUser(pendingUser);
    void refresh();
    navigate("/", { replace: true });
  }

  if (!status) {
    return <div className="center-page"><div className="card">{error ?? "Loading…"}</div></div>;
  }
  if (!status.setup_required && step !== "codes") {
    return (
      <div className="center-page">
        <div className="card">
          <h1>Setup is complete</h1>
          <p className="muted">An admin account already exists.</p>
          <a className="btn primary" href="/login">Go to sign in</a>
        </div>
      </div>
    );
  }
  if (!status.allowed_here) {
    return (
      <div className="center-page">
        <div className="card">
          <h1>Setup is only available locally</h1>
          <p className="muted">
            Open <code>http://localhost:7950/setup</code> on the machine that runs TeraOps to create the
            admin account.
          </p>
        </div>
      </div>
    );
  }

  return (
    <div className="center-page">
      <div className="card">
        <h1>Welcome to TeraOps</h1>
        <p className="muted small">Step {step === "account" ? 1 : step === "totp" ? 2 : 3} of 3</p>

        {step === "account" && (
          <form onSubmit={submitAccount}>
            {restart ? (
              <div className="info-box small" role="status" style={{ marginBottom: 12 }}>
                <strong>Restart 2FA enrolment.</strong> An admin account
                {status.pending_username ? <> (<code>{status.pending_username}</code>)</> : null} was created but its
                authenticator code was never confirmed{status.enrolment_expired ? " and the enrolment expired" : ""}.
                It cannot sign in. Enter the username and password again to get a new QR code; remove the old
                TeraOps entry from the authenticator app.
              </div>
            ) : (
              <p className="muted">Create the admin account.</p>
            )}
            <label className="field">
              <span>Username</span>
              <input value={username} onChange={(e) => setUsername(e.target.value)} autoCapitalize="none"
                autoComplete="username" pattern="[a-z0-9][a-z0-9._\-]{2,31}" required />
            </label>
            <label className="field">
              <span>Password (at least 12 characters)</span>
              <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} minLength={12}
                autoComplete="new-password" required />
            </label>
            <label className="field">
              <span>Repeat password</span>
              <input type="password" value={confirm} onChange={(e) => setConfirm(e.target.value)} minLength={12}
                autoComplete="new-password" required />
            </label>
            <label className="field">
              <span>Timezone for daily and monthly energy totals</span>
              <input value={timezone} onChange={(e) => setTimezone(e.target.value)} placeholder="UTC" maxLength={64} />
            </label>
            {error && <div className="error-box" role="alert">{error}</div>}
            <button className="btn primary block" style={{ marginTop: 12 }} disabled={busy}>
              {restart ? "Restart enrolment" : "Continue"}
            </button>
          </form>
        )}

        {step === "totp" && start && (
          <form onSubmit={submitCode}>
            <p className="muted">
              Scan this code with an authenticator app (for example Aegis, 2FAS or Google Authenticator), then
              enter the 6-digit code it shows.
              {start.expires_at ? ` This QR code is valid until ${new Date(start.expires_at).toLocaleTimeString()}; if it
              expires, reload this page to restart the enrolment.` : ""}
            </p>
            <div className="row" style={{ justifyContent: "center", margin: "12px 0" }}>
              <div className="qr">{qr && <img src={qr} alt="QR code for the authenticator app" />}</div>
            </div>
            <details className="small muted" style={{ marginBottom: 12 }}>
              <summary>Can't scan? Enter the key manually</summary>
              <code style={{ wordBreak: "break-all" }}>{start.totp_secret}</code>
            </details>
            <label className="field">
              <span>Code</span>
              <input inputMode="numeric" autoComplete="one-time-code" value={code} onChange={(e) => setCode(e.target.value)}
                maxLength={7} required autoFocus />
            </label>
            {error && <div className="error-box" role="alert">{error}</div>}
            <button className="btn primary block" style={{ marginTop: 12 }} disabled={busy}>Verify and create account</button>
          </form>
        )}

        {step === "codes" && (
          <div>
            <div className="warn-box">
              Save these recovery codes somewhere safe (a password manager or on paper). Each works once if
              you lose your phone. <strong>They will not be shown again.</strong>
            </div>
            <div className="codes" style={{ margin: "14px 0" }}>
              {codes.map((c) => <code key={c}>{c}</code>)}
            </div>
            <label className="row small">
              <input type="checkbox" checked={saved} onChange={(e) => setSaved(e.target.checked)} />
              I have saved my recovery codes
            </label>
            <button className="btn primary block" style={{ marginTop: 12 }} disabled={!saved} onClick={finish}>
              Open TeraOps
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
