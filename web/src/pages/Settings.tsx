import { useEffect, useState } from "react";
import { api, fieldErrors, numberOrNull } from "../api";
import { usePoll } from "../hooks";
import { ago, dateTime } from "../format";
import { currentSubscription, disablePush, enablePush, pushSupported } from "../push";
import { StepUpDialog } from "../components/StepUpDialog";

interface SettingsData {
  tariff: { currency: string; effective_per_kwh: number; supply_per_kwh: number | null; delivery_per_kwh: number | null };
  thresholds: Record<string, number>;
  general: { timezone: string };
  hiveos: { mode: "live" | "mock" | "disabled"; configured: boolean; last_poll_at: string | null; last_error: string | null; rigs: number };
  push: { enabled: boolean; subscriptions: number };
  simulator: { enabled: boolean; devices: number };
}

interface SessionInfo {
  id: string;
  ip: string;
  user_agent: string;
  device_label: string;
  last_seen_at: string;
  created_at: string;
  current: boolean;
}

const THRESHOLD_LABELS: Record<string, string> = {
  gpu_temp_warning: "GPU temperature warning (°C, for 2 min)",
  gpu_temp_critical: "GPU temperature critical (°C)",
  cpu_temp_warning: "CPU temperature warning (°C, for 5 min)",
  disk_used_percent: "Disk used (%)",
  memory_used_percent: "RAM used (%, for 15 min)",
  disk_hdd_temp_warning: "HDD temperature warning (°C, for 5 min)",
  disk_hdd_temp_critical: "HDD temperature critical (°C, for 5 min)",
  disk_ssd_temp_warning: "SATA SSD temperature warning (°C, for 5 min)",
  disk_ssd_temp_critical: "SATA SSD temperature critical (°C, for 5 min)",
  disk_nvme_temp_warning: "NVMe temperature warning (°C, for 5 min)",
  disk_nvme_temp_critical: "NVMe temperature critical (°C, for 5 min)",
};

/** A settings card: the body grows and the action footer sits at the bottom, aligned across the grid row. */
function Section({ title, children, actions, message }: {
  title: string;
  children: React.ReactNode;
  actions?: React.ReactNode;
  message?: React.ReactNode;
}) {
  return (
    <section className="card section with-actions" aria-label={title}>
      <h2>{title}</h2>
      <div className="card-body">{children}</div>
      {(actions || message) && (
        <div className="card-actions">
          {message}
          {actions && <div className="row">{actions}</div>}
        </div>
      )}
    </section>
  );
}

interface SecurityInfo {
  recovery_codes_left: number;
  recovery_codes_total: number;
  active_sessions: number;
}

function FieldError({ text }: { text?: string }) {
  return text ? <span className="field-error" role="alert">{text}</span> : null;
}

/** IANA zone names the browser knows, for the timezone suggestions. */
function timeZones(): string[] {
  const intl = Intl as unknown as { supportedValuesOf?: (key: string) => string[] };
  try {
    return intl.supportedValuesOf ? intl.supportedValuesOf("timeZone") : [];
  } catch {
    return [];
  }
}

export function Settings() {
  const { data, reload, error } = usePoll(() => api.get<SettingsData>("/v1/settings"), 0);
  const security = usePoll(() => api.get<SecurityInfo>("/v1/auth/security"), 0);
  const sessions = usePoll(() => api.get<SessionInfo[]>("/v1/auth/sessions"), 0);
  const [tariff, setTariff] = useState({ currency: "USD", effective: "", supply: "", delivery: "" });
  const [thresholds, setThresholds] = useState<Record<string, string>>({});
  const [timezone, setTimezone] = useState("UTC");
  const [message, setMessage] = useState<{ section: string; text: string; ok: boolean } | null>(null);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [pushOn, setPushOn] = useState(false);
  const [newCodes, setNewCodes] = useState<string[] | null>(null);
  const [regenOpen, setRegenOpen] = useState(false);
  const [removeSimOpen, setRemoveSimOpen] = useState(false);

  useEffect(() => {
    if (!data) return;
    setTariff({
      currency: data.tariff.currency,
      effective: String(data.tariff.effective_per_kwh),
      supply: data.tariff.supply_per_kwh?.toString() ?? "",
      delivery: data.tariff.delivery_per_kwh?.toString() ?? "",
    });
    setThresholds(Object.fromEntries(Object.entries(data.thresholds).map(([k, v]) => [k, String(v)])));
    setTimezone(data.general.timezone);
  }, [data]);

  useEffect(() => {
    currentSubscription().then((s) => setPushOn(!!s)).catch(() => setPushOn(false));
  }, []);

  /** Save one section. Field errors go next to their inputs (keyed "section.field"); returns success. */
  async function save(section: string, body: Record<string, unknown>, label = section): Promise<boolean> {
    setErrors((prev) => Object.fromEntries(Object.entries(prev).filter(([k]) => !k.startsWith(section + "."))));
    try {
      await api.patch(`/v1/settings/${section}`, body);
      return true;
    } catch (e) {
      const fields = fieldErrors(e);
      const known = Object.entries(fields).filter(([f]) => f in body);
      if (known.length > 0) {
        setErrors((prev) => ({ ...prev, ...Object.fromEntries(known.map(([f, m]) => [`${section}.${f}`, m])) }));
        setMessage({ section: label, text: "Check the highlighted fields.", ok: false });
      } else {
        setMessage({ section: label, text: e instanceof Error ? e.message : String(e), ok: false });
      }
      return false;
    }
  }

  async function saveTariff() {
    const tariffOk = await save("tariff", {
      currency: tariff.currency,
      effective_per_kwh: numberOrNull(tariff.effective),
      supply_per_kwh: numberOrNull(tariff.supply),
      delivery_per_kwh: numberOrNull(tariff.delivery),
    });
    const generalOk = await save("general", { timezone: timezone.trim() }, tariffOk ? "tariff" : "general");
    if (tariffOk && generalOk) setMessage({ section: "tariff", text: "Saved.", ok: true });
    reload();
  }

  async function saveThresholds() {
    const body = Object.fromEntries(Object.entries(thresholds).map(([k, v]) => [k, numberOrNull(v)]));
    if (await save("thresholds", body)) setMessage({ section: "thresholds", text: "Saved.", ok: true });
    reload();
  }

  const invalid = (key: string) => (errors[key] ? { "aria-invalid": true as const } : {});

  async function togglePush() {
    try {
      if (pushOn) {
        await disablePush();
        setPushOn(false);
        setMessage({ section: "push", text: "Push notifications turned off on this device.", ok: true });
      } else {
        await enablePush();
        setPushOn(true);
        setMessage({ section: "push", text: "Push notifications are on for this device.", ok: true });
      }
      reload();
    } catch (e) {
      setMessage({ section: "push", text: e instanceof Error ? e.message : String(e), ok: false });
    }
  }

  async function testPush() {
    try {
      const r = await api.post<{ sent: number }>("/v1/push/test");
      setMessage({ section: "push", text: `Test sent to ${r.sent} subscription(s).`, ok: true });
    } catch (e) {
      setMessage({ section: "push", text: e instanceof Error ? e.message : String(e), ok: false });
    }
  }

  async function revoke(id: string) {
    await api.del(`/v1/auth/sessions/${id}`);
    sessions.reload();
  }

  const msg = (section: string) =>
    message?.section === section ? (
      <div className={message.ok ? "info-box small" : "error-box small"} role="status">{message.text}</div>
    ) : null;

  if (error && !data) return <div className="error-box" role="alert">{error.message}</div>;
  if (!data) return <div className="spinner">Loading…</div>;

  return (
    <>
      <div className="page-head"><div><h1>Settings</h1></div></div>
      <div className="grid settings">
        <Section title="Electricity tariff" message={<>{msg("tariff")}{msg("general")}</>}
          actions={<button className="btn primary" onClick={saveTariff}>Save tariff</button>}>
          <label className="field"><span>Currency (ISO code)</span>
            <input value={tariff.currency} maxLength={3} {...invalid("tariff.currency")}
              onChange={(e) => setTariff({ ...tariff, currency: e.target.value.toUpperCase() })} />
            <FieldError text={errors["tariff.currency"]} /></label>
          <label className="field"><span>Effective price per kWh (all-in)</span>
            <input type="number" step="0.001" min={0} value={tariff.effective} {...invalid("tariff.effective_per_kwh")}
              onChange={(e) => setTariff({ ...tariff, effective: e.target.value })} />
            <FieldError text={errors["tariff.effective_per_kwh"]} /></label>
          <p className="small muted">Optional split. When both are set, supply + delivery replaces the effective price.</p>
          <div className="row" style={{ alignItems: "flex-start" }}>
            <label className="field" style={{ flex: 1 }}><span>Supply per kWh</span>
              <input type="number" step="0.001" min={0} value={tariff.supply} {...invalid("tariff.supply_per_kwh")}
                onChange={(e) => setTariff({ ...tariff, supply: e.target.value })} />
              <FieldError text={errors["tariff.supply_per_kwh"]} /></label>
            <label className="field" style={{ flex: 1 }}><span>Delivery per kWh</span>
              <input type="number" step="0.001" min={0} value={tariff.delivery} {...invalid("tariff.delivery_per_kwh")}
                onChange={(e) => setTariff({ ...tariff, delivery: e.target.value })} />
              <FieldError text={errors["tariff.delivery_per_kwh"]} /></label>
          </div>
          <label className="field"><span>Timezone for daily and monthly totals (IANA name)</span>
            <input value={timezone} list="tz-list" {...invalid("general.timezone")}
              onChange={(e) => setTimezone(e.target.value)} placeholder="America/New_York" />
            <datalist id="tz-list">{timeZones().map((z) => <option key={z} value={z} />)}</datalist>
            <FieldError text={errors["general.timezone"]} /></label>
        </Section>

        <Section title="Alert thresholds" message={msg("thresholds")}
          actions={<button className="btn primary" onClick={saveThresholds}>Save thresholds</button>}>
          {Object.keys(THRESHOLD_LABELS).map((k) => (
            <label className="field" key={k}><span>{THRESHOLD_LABELS[k]}</span>
              <input type="number" value={thresholds[k] ?? ""} {...invalid(`thresholds.${k}`)}
                onChange={(e) => setThresholds({ ...thresholds, [k]: e.target.value })} />
              <FieldError text={errors[`thresholds.${k}`]} /></label>
          ))}
        </Section>

        <Section title="Push notifications" message={msg("push")} actions={<>
          <button className="btn primary" onClick={togglePush} disabled={!pushSupported() || !data.push.enabled}>
            {pushOn ? "Turn off on this device" : "Turn on for this device"}
          </button>
          <button className="btn" onClick={testPush} disabled={data.push.subscriptions === 0}>Send test</button>
        </>}>
          <p className="muted small">
            Alerts are pushed to every browser or phone that turns this on. On a phone, install TeraOps first
            (browser menu → Add to Home screen). Push needs HTTPS when not on localhost.
          </p>
          <p>Server: {data.push.enabled ? "ready" : "not configured (VAPID_PRIVATE_KEY)"} · {data.push.subscriptions} subscription(s)</p>
          {!pushSupported() && <p className="small muted">This browser does not support Web Push.</p>}
        </Section>

        <Section title="HiveOS">
          <p>
            Mode: <span className={`badge ${data.hiveos.mode === "live" ? "good" : "neutral"}`}>{data.hiveos.mode}</span>
            {" "}· {data.hiveos.rigs} rig(s) · last poll {ago(data.hiveos.last_poll_at)}
          </p>
          {data.hiveos.mode === "mock" && (
            <p className="small muted">No HIVEOS_API_TOKEN is set, so TeraOps shows realistic sample rigs flagged as simulated. Add a read-only token to <code>.env</code> and restart the API to use your farm.</p>
          )}
          {data.hiveos.last_error && <div className="warn-box small">{data.hiveos.last_error}</div>}
        </Section>

        <Section title="Account security"
          actions={<button className="btn" onClick={() => setRegenOpen(true)}>Generate new recovery codes</button>}>
          <p>Recovery codes left:{" "}
            <strong>{security.data ? `${security.data.recovery_codes_left} of ${security.data.recovery_codes_total}` : "…"}</strong>
            {security.data && security.data.recovery_codes_left <= 3 && (
              <span className="badge warning" style={{ marginLeft: 8 }}>▲ generate new codes soon</span>
            )}
          </p>
          {newCodes && (
            <div style={{ marginTop: 12 }}>
              <div className="warn-box small">Save these now. The old codes no longer work. They will not be shown again.</div>
              <div className="codes" style={{ marginTop: 8 }}>{newCodes.map((c) => <code key={c}>{c}</code>)}</div>
            </div>
          )}
          <h3 style={{ marginTop: 16 }}>Sessions</h3>
          {(sessions.data ?? []).map((s) => (
            <div className="list-item row between" key={s.id}>
              <div>
                <div className="small">
                  <span title={s.user_agent || "No user agent sent"}>{s.device_label || "Unknown browser"}</span>{" "}
                  {s.current && <span className="badge info">this session</span>}
                </div>
                <div className="small muted">{s.ip} · signed in {dateTime(s.created_at)} · active {ago(s.last_seen_at)}</div>
              </div>
              {!s.current && <button className="btn small" onClick={() => revoke(s.id)}>Sign out</button>}
            </div>
          ))}
        </Section>

        {data.simulator.devices > 0 && (
          <Section title="Simulated devices" message={msg("simulated")}
            actions={<button className="btn danger" onClick={() => setRemoveSimOpen(true)}>Remove all simulated devices</button>}>
            <p>{data.simulator.devices} simulated device(s) are registered{data.simulator.enabled ? " and the simulator is enabled" : ""}.</p>
          </Section>
        )}
      </div>

      {regenOpen && (
        <StepUpDialog title="New recovery codes" action="regenerate_recovery_codes" target="" confirmLabel="Generate"
          warning="Your current recovery codes will stop working and ten new ones will be shown once."
          onClose={() => setRegenOpen(false)}
          onConfirmed={async (token) => {
            const r = await api.post<{ recovery_codes: string[] }>("/v1/auth/recovery-codes", {}, token);
            setNewCodes(r.recovery_codes);
            security.reload();
            setRegenOpen(false);
          }} />
      )}
      {removeSimOpen && (
        <StepUpDialog title="Remove simulated devices" action="remove_simulated" target="fleet" confirmLabel="Remove" danger
          warning="Every device flagged as simulated (simulator and HiveOS mock) will be removed. Real devices are not touched."
          onClose={() => setRemoveSimOpen(false)}
          onConfirmed={async (token) => {
            const r = await api.del<{ removed: number }>("/v1/devices/simulated", token);
            reload();
            return `${r.removed} simulated device(s) removed.`;
          }} />
      )}
    </>
  );
}
