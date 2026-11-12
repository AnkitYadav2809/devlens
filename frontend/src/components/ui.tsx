import { AlertTriangle, CheckCircle2, Info, ScanSearch, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

export function LogoMark({ size = 16 }: { size?: number }) {
  return (
    <span className="logo-mark">
      <ScanSearch size={size} strokeWidth={2.25} />
    </span>
  );
}

export function initials(text: string): string {
  const name = text.split("@")[0];
  const parts = name.split(/[\s._-]+/).filter(Boolean);
  return ((parts[0]?.[0] ?? "") + (parts[1]?.[0] ?? parts[0]?.[1] ?? "")).toUpperCase() || "?";
}

export function Avatar({ label, small }: { label: string; small?: boolean }) {
  return (
    <span className={small ? "avatar sm" : "avatar"} aria-hidden>
      {initials(label)}
    </span>
  );
}

export function Alert({ kind, children }: { kind: "error" | "success" | "notice"; children: ReactNode }) {
  const Icon = kind === "error" ? AlertTriangle : kind === "success" ? CheckCircle2 : Info;
  return (
    <div className={kind} role={kind === "error" ? "alert" : "status"}>
      <Icon size={16} />
      <div>{children}</div>
    </div>
  );
}

export function EmptyState({
  icon: Icon,
  title,
  children,
}: {
  icon: LucideIcon;
  title: string;
  children?: ReactNode;
}) {
  return (
    <div className="empty">
      <span className="empty-icon">
        <Icon size={20} />
      </span>
      <h2>{title}</h2>
      {children}
    </div>
  );
}

export function PageHeader({ title, description, children }: { title: string; description?: string; children?: ReactNode }) {
  return (
    <header className="page-header">
      <div>
        <h1>{title}</h1>
        {description && <p>{description}</p>}
      </div>
      {children}
    </header>
  );
}
