import { X } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";

import { api, type Budget, type ModelPrice } from "../api";
import { Alert } from "./ui";

/** Admin editor for a project's monthly budget and its per-model token prices. */
export default function BudgetModal({
  budget,
  onClose,
  onSaved,
}: {
  budget: Budget;
  onClose: () => void;
  onSaved: () => void;
}) {
  const [usd, setUsd] = useState(budget.budget_usd?.toString() ?? "");
  const [tokens, setTokens] = useState(budget.token_budget?.toString() ?? "");
  const [prices, setPrices] = useState<ModelPrice[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api.prices(budget.project_id).then(setPrices, (e) => setError(e.message));
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [budget.project_id, onClose]);

  const setPrice = (model: string, field: "input_per_1k" | "output_per_1k", value: string) =>
    setPrices((ps) => ps?.map((p) => (p.model === model ? { ...p, [field]: Number(value) || 0 } : p)) ?? null);

  const save = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.setBudget(budget.project_id, usd ? Number(usd) : null, tokens ? Number(tokens) : null);
      if (prices) {
        await api.setPrices(
          budget.project_id,
          prices.map(({ model, input_per_1k, output_per_1k }) => ({ model, input_per_1k, output_per_1k })),
        );
      }
      onSaved();
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  };

  return (
    <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <form className="card modal" role="dialog" aria-modal="true" aria-label="Budget and prices" onSubmit={save}>
        <div className="card-header">
          <div>
            <h2>{budget.name}: budget & prices</h2>
            <p className="hint">Leave a budget empty for no limit.</p>
          </div>
          <button type="button" className="icon-btn" aria-label="Close" onClick={onClose}>
            <X size={18} />
          </button>
        </div>

        <div className="row">
          <label className="grow">
            Monthly cost budget (USD)
            <input type="number" min="0.01" step="0.01" placeholder="No limit" value={usd} onChange={(e) => setUsd(e.target.value)} />
          </label>
          <label className="grow">
            Monthly token budget
            <input type="number" min="1" step="1000" placeholder="No limit" value={tokens} onChange={(e) => setTokens(e.target.value)} />
          </label>
        </div>

        <div className="stack" style={{ gap: "0.4rem" }}>
          <h3 style={{ margin: 0 }}>Price per 1,000 tokens</h3>
          <p className="hint">
            Local Ollama models are free, so these default to $0. Set the price of a hosted model to see what the same
            usage would cost there. History is re-costed at current prices.
          </p>
          {!prices ? (
            <p className="muted">Loading…</p>
          ) : (
            <div className="table-wrap">
              <table className="table">
                <thead>
                  <tr>
                    <th>Model</th>
                    <th className="num">Input $</th>
                    <th className="num">Output $</th>
                  </tr>
                </thead>
                <tbody>
                  {prices.map((p) => (
                    <tr key={p.model}>
                      <td>
                        {p.model} {p.used && <span className="badge">used</span>}
                      </td>
                      <td className="num">
                        <input
                          type="number"
                          min="0"
                          step="0.0001"
                          aria-label={`${p.model} input price`}
                          value={p.input_per_1k}
                          onChange={(e) => setPrice(p.model, "input_per_1k", e.target.value)}
                        />
                      </td>
                      <td className="num">
                        <input
                          type="number"
                          min="0"
                          step="0.0001"
                          aria-label={`${p.model} output price`}
                          value={p.output_per_1k}
                          onChange={(e) => setPrice(p.model, "output_per_1k", e.target.value)}
                        />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>

        {error && <Alert kind="error">{error}</Alert>}
        <div className="row" style={{ justifyContent: "flex-end" }}>
          <button type="button" className="secondary" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" disabled={busy}>
            {busy ? "Saving…" : "Save"}
          </button>
        </div>
      </form>
    </div>
  );
}
