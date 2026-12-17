import { Link } from "react-router-dom";
import { useAuth } from "../auth";

/** Mobile menu for pages that do not fit the bottom bar. */
export function More() {
  const { user, logout } = useAuth();
  return (
    <>
      <div className="page-head"><div><h1>More</h1><p>Signed in as {user?.username}</p></div></div>
      <div className="card">
        <div className="list-item"><Link to="/audit">Audit log</Link></div>
        <div className="list-item"><Link to="/settings">Settings</Link></div>
        <div className="list-item"><button className="btn ghost" onClick={() => logout()}>Sign out</button></div>
      </div>
    </>
  );
}
