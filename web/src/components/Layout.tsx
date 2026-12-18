import { useEffect, useRef } from "react";
import { NavLink, Outlet, useLocation } from "react-router-dom";
import { useAuth } from "../auth";
import { api } from "../api";
import { usePoll } from "../hooks";

const icons: Record<string, string> = {
  overview: "M3 3h8v8H3zM13 3h8v5h-8zM13 10h8v11h-8zM3 13h8v8H3z",
  alerts: "M12 3a6 6 0 0 0-6 6v4l-2 3h16l-2-3V9a6 6 0 0 0-6-6zm-2 15a2 2 0 0 0 4 0",
  energy: "M13 2 4 14h7l-1 8 9-12h-7z",
  add: "M12 5v14M5 12h14",
  more: "M5 12h.01M12 12h.01M19 12h.01",
};

function Icon({ name }: { name: string }) {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round"
      strokeLinejoin="round" aria-hidden="true">
      <path d={icons[name]} />
    </svg>
  );
}

const LINKS: { to: string; label: string; end?: boolean; alerts?: boolean }[] = [
  { to: "/", label: "Overview", end: true },
  { to: "/alerts", label: "Alerts", alerts: true },
  { to: "/energy", label: "Energy" },
  { to: "/devices/add", label: "Add device" },
  { to: "/audit", label: "Audit log" },
  { to: "/settings", label: "Settings" },
];

export function Layout() {
  const menuRef = useRef<HTMLDetailsElement>(null);
  const location = useLocation();
  // Close the compact menu after navigating.
  useEffect(() => {
    if (menuRef.current) menuRef.current.open = false;
  }, [location.pathname]);
  const { user, logout } = useAuth();
  const { data: alerts } = usePoll(
    () => api.get<{ firing: number }>("/v1/alerts/summary").catch(() => ({ firing: 0 })),
    30000,
  );
  const firing = alerts?.firing ?? 0;
  const badge = firing > 0 ? <span className="nav-badge" aria-label={`${firing} active alerts`}>{firing}</span> : null;

  return (
    <div className="app">
      <header className="topbar">
        <NavLink to="/" className="brand">
          <img src="/icons/icon.svg" alt="" />
          TeraOps
        </NavLink>
        {/* Wide screens: one line of links that never wrap. */}
        <nav className="topnav" aria-label="Main">
          {LINKS.map((l) => (
            <NavLink key={l.to} to={l.to} end={l.end}>{l.label}{l.alerts && badge}</NavLink>
          ))}
        </nav>
        {/* Medium screens: the same links in a compact menu instead of a wrapped row. */}
        <details className="topmenu" ref={menuRef}>
          <summary aria-label="Menu">Menu{badge}</summary>
          <nav aria-label="Main (compact)">
            {LINKS.map((l) => (
              <NavLink key={l.to} to={l.to} end={l.end}>{l.label}{l.alerts && badge}</NavLink>
            ))}
          </nav>
        </details>
        <span className="spacer" />
        <span className="small muted user">{user?.username}</span>
        <button className="btn ghost small" onClick={() => logout()}>Sign out</button>
      </header>
      <main>
        <Outlet />
      </main>
      <nav className="bottomnav" aria-label="Main">
        <NavLink to="/" end><Icon name="overview" />Overview</NavLink>
        <NavLink to="/alerts"><Icon name="alerts" /><span>Alerts{badge}</span></NavLink>
        <NavLink to="/energy"><Icon name="energy" />Energy</NavLink>
        <NavLink to="/devices/add"><Icon name="add" />Add</NavLink>
        <NavLink to="/more"><Icon name="more" />More</NavLink>
      </nav>
    </div>
  );
}
