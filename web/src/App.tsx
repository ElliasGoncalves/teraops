import { useEffect, useState, type ReactNode } from "react";
import { Navigate, Route, Routes, useLocation } from "react-router-dom";
import { api } from "./api";
import { useAuth } from "./auth";
import { Layout } from "./components/Layout";
import { AddDevice } from "./pages/AddDevice";
import { Alerts } from "./pages/Alerts";
import { Audit } from "./pages/Audit";
import { DeviceDetail } from "./pages/DeviceDetail";
import { Energy } from "./pages/Energy";
import { Login } from "./pages/Login";
import { More } from "./pages/More";
import { Overview } from "./pages/Overview";
import { Settings } from "./pages/Settings";
import { Setup } from "./pages/Setup";

function RequireAuth({ children }: { children: ReactNode }) {
  const { user, loading } = useAuth();
  const location = useLocation();
  const [setupRequired, setSetupRequired] = useState<boolean | null>(null);

  useEffect(() => {
    if (!loading && !user) {
      api.get<{ setup_required: boolean }>("/v1/setup/status")
        .then((s) => setSetupRequired(s.setup_required))
        .catch(() => setSetupRequired(false));
    }
  }, [loading, user]);

  if (loading) return <div className="spinner">Loading…</div>;
  if (!user) {
    if (setupRequired === null) return <div className="spinner">Loading…</div>;
    return <Navigate to={setupRequired ? "/setup" : "/login"} replace state={{ from: location.pathname }} />;
  }
  return <>{children}</>;
}

export function App() {
  return (
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route path="/setup" element={<Setup />} />
      <Route element={<RequireAuth><Layout /></RequireAuth>}>
        <Route index element={<Overview />} />
        <Route path="devices/add" element={<AddDevice />} />
        <Route path="devices/:id" element={<DeviceDetail />} />
        <Route path="alerts" element={<Alerts />} />
        <Route path="energy" element={<Energy />} />
        <Route path="audit" element={<Audit />} />
        <Route path="settings" element={<Settings />} />
        <Route path="more" element={<More />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}
