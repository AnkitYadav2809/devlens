import { AlertTriangle, CheckCircle2, Info, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

/** The DevLens mark. Its box size comes from where it's used (CSS); `size` is kept for callers. */
export function LogoMark(_props: { size?: number }) {
  return <img className="logo-mark" src="/logo.png" alt="" aria-hidden draggable={false} />;
}

export function initials(text: string): string {
  const name = text.split("@")[0];
  const parts = name.split(/[\s._-]+/).filter(Boolean);
  return ((parts[0]?.[0] ?? "") + (parts[1]?.[0] ?? parts[0]?.[1] ?? "")).toUpperCase() || "?";
}

/** A stable hue from a name, so each project keeps its color everywhere. */
export function hueOf(name: string) {
  let h = 0;
  for (const ch of name) h = (h * 31 + ch.charCodeAt(0)) % 360;
  return h;
}

export function ProjectTile({ name, small }: { name: string; small?: boolean }) {
  return (
    <span className={`tile hued ${small ? "sm" : ""}`} style={{ ["--hue" as string]: hueOf(name) }} aria-hidden>
      {initials(name)}
    </span>
  );
}

export function Avatar({ label, small }: { label: string; small?: boolean }) {
  return (
    <span className={small ? "avatar sm" : "avatar"} style={{ ["--hue" as string]: hueOf(label) }} aria-hidden>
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

export function PageHeader({ title, description, children, icon: Icon, hue }: {
  title: string; description?: string; children?: ReactNode; icon?: LucideIcon; hue?: number;
}) {
  return (
    <header className="page-header">
      {Icon && <span className="page-icon" style={{ ["--hue" as string]: hue ?? 170 }} aria-hidden><Icon size={22} /></span>}
      <div className="grow">
        <h1>{title}</h1>
        {description && <p>{description}</p>}
      </div>
      {children}
    </header>
  );
}
