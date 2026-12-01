// The dialog that adds an OpenAI-compatible endpoint (an institution's model
// gateway, a vLLM or LM Studio server, ...) to providers.toml: its name, address
// and key, and the models to offer with their limits. "List models" asks the
// server for its models with the key given; a model it does not list can be added
// by name. Saved endpoints are listed above the form, to change or remove.

import { useEffect, useState } from "react";

import { api, type EndpointInfo, type EndpointModel } from "../api";
import { useController, useSel } from "../context";
import { CloseIcon, TrashIcon } from "../icons";
import { Dialog } from "./Dialog";

const NAME_RULE = /^[a-z][a-z0-9_-]*$/;
const ADDRESS_RULE = /^https?:\/\/[^/\s]+/;

interface Row extends EndpointModel {
  offer: boolean;
  typed?: boolean;
}

const EMPTY = { name: "", base_url: "", key: "" };

export function Providers() {
  const open = useSel((s) => s.providersOpen);
  const controller = useController();
  const [saved, setSaved] = useState<EndpointInfo[]>([]);
  const [form, setForm] = useState(EMPTY);
  const [rows, setRows] = useState<Row[]>([]);
  const [busy, setBusy] = useState<"list" | "save" | null>(null);
  const [error, setError] = useState<string | null>(null);

  const reload = async () => setSaved(await api.providers());

  useEffect(() => {
    if (open) void reload();
    else {
      setForm(EMPTY);
      setRows([]);
      setError(null);
    }
  }, [open]);

  if (!open) return null;

  const run = async (what: "list" | "save", action: () => Promise<void>) => {
    setBusy(what);
    setError(null);
    try {
      await action();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  // The server's models, keeping what was already chosen for each.
  const list = () =>
    run("list", async () => {
      const { models } = await api.probeProvider(form.base_url, form.key);
      const chosen = new Map(rows.map((r) => [r.id, r]));
      const listed = models.map((m) => chosen.get(m.id) ?? { ...m, offer: false });
      const kept = rows.filter((r) => r.id && !models.some((m) => m.id === r.id));
      setRows([...listed, ...kept]);
    });

  const save = () =>
    run("save", async () => {
      const offered = rows.filter((r) => r.offer && r.id.trim());
      await api.saveProvider({
        ...form,
        models: offered.map(({ offer: _o, typed: _t, ...model }) => model),
      });
      setForm(EMPTY);
      setRows([]);
      await reload();
      await controller.providersChanged();
    });

  const remove = (name: string) =>
    run("save", async () => {
      await api.deleteProvider(name);
      await reload();
      await controller.providersChanged();
    });

  const edit = (endpoint: EndpointInfo) => {
    setForm({ name: endpoint.name, base_url: endpoint.base_url, key: "" });
    setRows(endpoint.models.map((m) => ({ ...m, offer: true })));
    setError(null);
  };

  const setRow = (i: number, patch: Partial<Row>) =>
    setRows((current) => current.map((r, j) => (j === i ? { ...r, ...patch } : r)));
  const tokens = (text: string) => (text.trim() ? Math.max(1, Math.round(Number(text))) : null);

  const editing = saved.some((e) => e.name === form.name);
  const valid = NAME_RULE.test(form.name) && ADDRESS_RULE.test(form.base_url);

  return (
    <Dialog className="providers-dialog" label="Add a provider" onClose={() => controller.closeProviders()}>
      <div className="modal-head">
        <h2>Add a provider</h2>
        <button className="icon-btn" aria-label="Close" onClick={() => controller.closeProviders()}>
          <CloseIcon />
        </button>
      </div>
      <p className="api-keys-sub">
        A server that speaks OpenAI&apos;s API, such as your institution&apos;s model gateway. Its
        models then appear in the model menu.
      </p>

      {saved.length ? (
        <div className="providers-saved">
          {saved.map((e) => (
            <div className="providers-saved-row" key={e.name}>
              <button type="button" className="skill-text-btn" onClick={() => edit(e)}>
                {e.label}
              </button>
              <code className="api-keys-var">{e.base_url}</code>
              <button
                className="icon-btn"
                aria-label={`Remove ${e.label}`}
                disabled={busy !== null}
                onClick={() => void remove(e.name)}
              >
                <TrashIcon />
              </button>
            </div>
          ))}
        </div>
      ) : null}

      <div className="providers-form">
        <label>
          Name
          <input
            value={form.name}
            placeholder="gateway"
            onChange={(e) => setForm({ ...form, name: e.target.value.trim().toLowerCase() })}
          />
        </label>
        <label>
          Address
          <input
            value={form.base_url}
            placeholder="https://llm.example.org/v1"
            onChange={(e) => setForm({ ...form, base_url: e.target.value.trim() })}
          />
        </label>
        <label>
          API key
          <input
            type="password"
            autoComplete="off"
            value={form.key}
            placeholder={editing ? "Leave empty to keep the saved key" : "Paste the key"}
            onChange={(e) => setForm({ ...form, key: e.target.value })}
          />
        </label>
      </div>

      <div className="providers-actions">
        <button
          className="btn"
          disabled={!ADDRESS_RULE.test(form.base_url) || busy !== null}
          onClick={() => void list()}
        >
          {busy === "list" ? "Listing…" : "List models"}
        </button>
        <button
          type="button"
          className="skill-text-btn"
          onClick={() => setRows((current) => [...current, { id: "", offer: true, typed: true }])}
        >
          Add a model by name
        </button>
      </div>

      {rows.length ? (
        <table className="providers-models">
          <thead>
            <tr>
              <th />
              <th>Model</th>
              <th>Input tokens</th>
              <th>Output tokens</th>
              <th>Images</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r, i) => (
              <tr key={i}>
                <td>
                  <input
                    type="checkbox"
                    aria-label={`Offer ${r.id || "this model"}`}
                    checked={r.offer}
                    onChange={(e) => setRow(i, { offer: e.target.checked })}
                  />
                </td>
                <td>
                  {r.typed ? (
                    <input
                      aria-label="Model name"
                      value={r.id}
                      onChange={(e) => setRow(i, { id: e.target.value.trim() })}
                    />
                  ) : (
                    r.id
                  )}
                </td>
                <td>
                  <input
                    type="number"
                    aria-label={`Input tokens for ${r.id}`}
                    value={r.max_input_tokens ?? ""}
                    onChange={(e) => setRow(i, { max_input_tokens: tokens(e.target.value) })}
                  />
                </td>
                <td>
                  <input
                    type="number"
                    aria-label={`Output tokens for ${r.id}`}
                    value={r.max_output_tokens ?? ""}
                    onChange={(e) => setRow(i, { max_output_tokens: tokens(e.target.value) })}
                  />
                </td>
                <td>
                  <input
                    type="checkbox"
                    aria-label={`${r.id} takes images`}
                    checked={r.supports_vision ?? true}
                    onChange={(e) => setRow(i, { supports_vision: e.target.checked })}
                  />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}

      {error ? <p className="api-keys-error">{error}</p> : null}

      <div className="modal-foot">
        <button className="btn primary" disabled={!valid || busy !== null} onClick={() => void save()}>
          {busy === "save" ? "Saving…" : "Save"}
        </button>
      </div>
    </Dialog>
  );
}
