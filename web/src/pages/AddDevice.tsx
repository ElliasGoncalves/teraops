import { useEffect, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import type { Device } from "../types";

interface Pairing {
  id: string;
  code: string;
  name: string;
  expires_at: string;
  server_url: string;
  install: { linux: string; windows: string };
}

export function AddDevice() {
  const [name, setName] = useState("");
  const [type, setType] = useState("server");
  const [os, setOs] = useState<"linux" | "windows">("linux");
  const [pairing, setPairing] = useState<Pairing | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [paired, setPaired] = useState<Device | null>(null);
  const [now, setNow] = useState(Date.now());

  useEffect(() => {
    if (!pairing || paired) return;
    const id = window.setInterval(async () => {
      setNow(Date.now());
      try {
        const status = await api.get<{ device_id: string | null }>(`/v1/devices/pairing-codes/${pairing.id}`);
        if (status.device_id) setPaired(await api.get<Device>(`/v1/devices/${status.device_id}`));
      } catch {
        /* keep waiting */
      }
    }, 3000);
    return () => window.clearInterval(id);
  }, [pairing, paired]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setPaired(null);
    try {
      setPairing(await api.post<Pairing>("/v1/devices/pairing-codes", { name: name.trim(), device_type: type }));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  const secondsLeft = pairing ? Math.max(0, Math.round((Date.parse(pairing.expires_at) - now) / 1000)) : 0;

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Add device</h1>
          <p>Create a pairing code, then run the agent on the device. The agent connects out to TeraOps; the device needs no open port.</p>
        </div>
      </div>
      <div className="grid two">
        <form className="card with-actions" onSubmit={submit}>
          <h2>1. Name the device</h2>
          <div className="card-body">
            <label className="field"><span>Name</span>
              <input value={name} onChange={(e) => setName(e.target.value)} maxLength={64} placeholder="gpu-server" required /></label>
            <label className="field"><span>Type</span>
              <select value={type} onChange={(e) => setType(e.target.value)}>
                <option value="server">Server</option>
                <option value="desktop">Desktop</option>
                <option value="notebook">Notebook</option>
              </select></label>
            <p className="small muted">Mining rigs managed by HiveOS appear automatically once the HiveOS token is set.</p>
          </div>
          <div className="card-actions">
            {error && <div className="error-box" role="alert">{error}</div>}
            <div className="row"><button className="btn primary" type="submit">Create pairing code</button></div>
          </div>
        </form>

        {pairing && (
          <div className="card">
            <h2>2. Install and pair</h2>
            {paired ? (
              <div className="info-box" role="status">
                <strong>{paired.name}</strong> is paired. <Link to={`/devices/${paired.id}`}>Open the device</Link>.
              </div>
            ) : (
              <>
                <p>Pairing code (single use, {secondsLeft > 0 ? `expires in ${Math.floor(secondsLeft / 60)}:${String(secondsLeft % 60).padStart(2, "0")}` : "expired"}):</p>
                <p className="hero mono" aria-label="Pairing code">{pairing.code}</p>
                <div className="segmented" role="group" aria-label="Operating system">
                  <button aria-pressed={os === "linux"} onClick={() => setOs("linux")} type="button">Linux</button>
                  <button aria-pressed={os === "windows"} onClick={() => setOs("windows")} type="button">Windows</button>
                </div>
                <p className="small muted" style={{ marginTop: 10 }}>
                  Copy <code>{os === "linux" ? "teraops-agent-linux-amd64" : "teraops-agent-windows-amd64.exe"}</code> from{" "}
                  <code>dist/</code> to the device, then run{os === "linux" ? " (as root)" : " in PowerShell"}:
                </p>
                <pre className="cmd">{pairing.install[os]}</pre>
                <p className="small muted">
                  The new device starts in dry-run mode with every action disabled. Edit its <code>agent.yaml</code> to allow
                  actions. Waiting for the device to connect…
                </p>
              </>
            )}
          </div>
        )}
      </div>
    </>
  );
}
