import { X } from "lucide-react";
import { useEffect, type ReactNode } from "react";

import type { ConnectorKind } from "../api";
import { LogoPlate } from "./SourceLogo";

export function Dialog({ label, onClose, children }: { label: string; onClose: () => void; children: ReactNode }) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  // No close on a backdrop click: a half-typed token would be lost to a stray click.
  return (
    <div className="modal-backdrop">
      <div className="card modal connector-modal" role="dialog" aria-modal="true" aria-label={label}>
        {children}
      </div>
    </div>
  );
}

export function DialogHeader({
  title,
  subtitle,
  kind,
  onClose,
  disabled,
}: {
  title: string;
  subtitle?: ReactNode;
  kind?: ConnectorKind;
  onClose: () => void;
  disabled?: boolean;
}) {
  return (
    <div className="dialog-head">
      {kind && <LogoPlate kind={kind} size="lg" />}
      <div className="grow">
        <h2>{title}</h2>
        {subtitle && <p className="hint">{subtitle}</p>}
      </div>
      <button type="button" className="icon-btn" aria-label="Close" onClick={onClose} disabled={disabled}>
        <X size={18} />
      </button>
    </div>
  );
}
