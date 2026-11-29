import { Bell, CheckCheck } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";

import { api, type AppNotification } from "../api";

const RECONNECT_MS = 5_000;

function ago(iso: string | null) {
  if (!iso) return "";
  const s = Math.round((Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return new Date(iso).toLocaleDateString();
}

/**
 * The bell: what needs you (a fix to review, an approval), what happened (a deploy failed, an
 * incident opened, an analysis finished). Updates live; the count is what's unread.
 */
export default function NotificationBell() {
  const navigate = useNavigate();
  const [items, setItems] = useState<AppNotification[]>([]);
  const [unread, setUnread] = useState(0);
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);

  useEffect(() => {
    api.notifications().then((r) => {
      setItems(r.items);
      setUnread(r.unread);
    }, () => {});
    // Live: follow the stream, and come back after a dropped connection.
    const controller = new AbortController();
    let timer: number | undefined;
    const follow = async () => {
      try {
        for await (const ev of api.notificationStream(controller.signal)) {
          if (ev.event === "notification") {
            setItems((list) => [ev.data, ...list.filter((n) => n.id !== ev.data.id)].slice(0, 50));
            setUnread((n) => n + 1);
          }
        }
      } catch {
        /* dropped */
      }
      if (!controller.signal.aborted) timer = window.setTimeout(follow, RECONNECT_MS);
    };
    follow();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, []);

  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => box.current && !box.current.contains(e.target as Node) && setOpen(false);
    const esc = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", esc);
    return () => {
      document.removeEventListener("mousedown", close);
      document.removeEventListener("keydown", esc);
    };
  }, [open]);

  const openOne = (n: AppNotification) => {
    if (!n.read) {
      api.readNotification(n.id).catch(() => {});
      setItems((list) => list.map((x) => (x.id === n.id ? { ...x, read: true } : x)));
      setUnread((c) => Math.max(0, c - 1));
    }
    setOpen(false);
    if (n.link?.startsWith("/")) navigate(n.link);
    else if (n.link) window.open(n.link, "_blank", "noreferrer");
  };

  const readAll = () => {
    api.readAllNotifications().catch(() => {});
    setItems((list) => list.map((x) => ({ ...x, read: true })));
    setUnread(0);
  };

  return (
    <div className="bell" ref={box}>
      <button
        className="bell-button"
        aria-label={unread ? `Notifications, ${unread} unread` : "Notifications"}
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
      >
        <Bell size={17} />
        {unread > 0 && <span className="bell-count">{unread > 99 ? "99+" : unread}</span>}
      </button>
      {open && (
        <div className="bell-panel" role="dialog" aria-label="Notifications">
          <div className="bell-head">
            <strong>Notifications</strong>
            {unread > 0 && (
              <button className="link small" onClick={readAll}>
                <CheckCheck size={14} /> Mark all read
              </button>
            )}
          </div>
          {items.length === 0 ? (
            <p className="hint bell-empty">Nothing yet. Fixes, approvals, deploys and incidents show up here.</p>
          ) : (
            <ul className="bell-list">
              {items.map((n) => (
                <li key={n.id}>
                  <button className={`bell-item ${n.read ? "" : "unread"} kind-${n.kind}`} onClick={() => openOne(n)}>
                    <span className="bell-title">{n.title}</span>
                    {n.body && <span className="bell-body">{n.body}</span>}
                    <span className="bell-when">{ago(n.created_at)}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
