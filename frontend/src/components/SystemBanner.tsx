import { Cloud, ServerCrash } from "lucide-react";
import { useEffect, useState } from "react";

import { api, type SystemStatus } from "../api";

const CHECK_EVERY_MS = 60_000;

/** Warns when background jobs can't run, or when the model isn't local. */
export default function SystemBanner() {
  const [status, setStatus] = useState<SystemStatus | null>(null);

  useEffect(() => {
    const check = () => api.systemStatus().then(setStatus, () => {});
    check();
    const timer = window.setInterval(check, CHECK_EVERY_MS);
    return () => window.clearInterval(timer);
  }, []);

  if (!status) return null;
  return (
    <>
      {!status.worker && (
        <div className="system-banner warn" role="status">
          <ServerCrash size={15} />
          <span>
            The background worker isn't running, so incident timelines, digests, evaluations, connector syncs and emails
            are waiting. Start it from <code>backend/</code> with <code>arq app.worker.WorkerSettings</code>.
          </span>
        </div>
      )}
      {status.model.remote && (
        <div className="system-banner" role="status">
          <Cloud size={15} />
          <span>
            The model <strong>{status.model.name}</strong> runs on Ollama's cloud: redacted questions and evidence leave
            this machine.
          </span>
        </div>
      )}
      {!status.model.reachable && (
        <div className="system-banner warn" role="status">
          <ServerCrash size={15} />
          <span>
            Can't reach Ollama or the model <strong>{status.model.name}</strong>. Check that Ollama is running and the
            model is pulled.
          </span>
        </div>
      )}
    </>
  );
}
