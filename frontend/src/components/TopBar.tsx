import { BarChart3, FolderOpen, LogOut, UserRound } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link, NavLink, useNavigate } from "react-router-dom";

import { useAuth } from "../auth";
import SystemBanner from "./SystemBanner";
import { Avatar, LogoMark } from "./ui";

function UserMenu() {
  const { user, logout } = useAuth();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => {
      if (!ref.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [open]);

  if (!user) return null;
  return (
    <div className="user-menu" ref={ref}>
      <button aria-label="Account menu" aria-expanded={open} onClick={() => setOpen(!open)}>
        <Avatar label={user.display_name || user.email} />
      </button>
      {open && (
        <div className="menu" role="menu">
          <div className="menu-label">
            <strong>{user.display_name || "Signed in as"}</strong>
            {user.email}
          </div>
          <button
            role="menuitem"
            onClick={() => {
              setOpen(false);
              navigate("/profile");
            }}
          >
            <UserRound size={15} /> Profile & settings
          </button>
          <button role="menuitem" onClick={logout}>
            <LogOut size={15} /> Sign out
          </button>
        </div>
      )}
    </div>
  );
}

export default function TopBar({ children }: { children?: ReactNode }) {
  return (
    <>
    <header className="topbar">
      <div className="topbar-left">
        <Link to="/" className="brand">
          <LogoMark />
          DevLens
        </Link>
        {children}
      </div>
      <div className="topbar-right">
        <nav className="topnav" aria-label="Main">
          <NavLink to="/" end>
            <FolderOpen size={15} /> <span>Projects</span>
          </NavLink>
          <NavLink to="/insights">
            <BarChart3 size={15} /> <span>Insights</span>
          </NavLink>
        </nav>
        <UserMenu />
      </div>
    </header>
    <SystemBanner />
    </>
  );
}
