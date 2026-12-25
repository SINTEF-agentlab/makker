// The API-keys modal, which opens when the chosen model needs a provider key the
// server doesn't have (blocking the session or a model switch). Settings lists the
// keys at any time. Keys are saved to the server's global .env via POST
// /credentials; only masked previews are shown.

import { useEffect, useRef } from "react";

import type { CredentialInfo } from "../api";
import { useController, useSel } from "../context";
import { CloseIcon } from "../icons";
import { Dialog } from "./Dialog";
import { SaveField } from "./Listing";

export function ApiKeys() {
  const open = useSel((s) => s.apiKeys.open);
  const required = useSel((s) => s.apiKeys.required);
  const credentials = useSel((s) => s.credentials);
  const controller = useController();
  const requiredInput = useRef<HTMLInputElement>(null);

  // Focus the provider that is being asked for, so the user can type straight away.
  useEffect(() => {
    if (open && required) requiredInput.current?.focus();
  }, [open, required]);

  if (!open || !required) return null;

  // Always have a row for the required provider, even if the status list is empty.
  const rows: CredentialInfo[] = credentials.length
    ? credentials
    : [{ ...required, is_set: false, masked: null, source: "none", shadowed: false }];
  const satisfied = rows.some((c) => c.provider === required.provider && c.is_set);

  return (
    <Dialog className="api-keys" label="API keys" onClose={() => controller.closeKeys(false)}>
      <div className="modal-head">
        <h2>API keys</h2>
        <button className="icon-btn" aria-label="Close" onClick={() => controller.closeKeys(false)}>
          <CloseIcon />
        </button>
      </div>

      <p className="api-keys-banner">
        {required.label} needs an API key before this can run. Paste it below to continue.
      </p>

      <div className="api-keys-rows">
        {rows.map((c) => (
          <div className="api-keys-row" key={c.provider}>
            <div className="api-keys-meta">
              <span className="api-keys-name">{c.label}</span>
              <code className="api-keys-var">{c.env_var}</code>
              <span className={`api-keys-status ${statusClass(c)}`}>{keyStatus(c)}</span>
            </div>
            <SaveField
              secret
              label={`API key for ${c.label}`}
              placeholder={c.is_set ? "Replace the saved key" : `Paste ${c.env_var}`}
              inputRef={required.provider === c.provider ? requiredInput : undefined}
              onSave={(key) => controller.submitCredential(c.provider, key)}
            />
          </div>
        ))}
      </div>

      <div className="modal-foot">
        <button className="btn" onClick={() => controller.useAnotherModel()}>
          Use another model
        </button>
        <button
          className="btn primary"
          disabled={!satisfied}
          onClick={() => controller.closeKeys(true)}
        >
          Continue
        </button>
      </div>
    </Dialog>
  );
}

export function keyStatus(c: CredentialInfo): string {
  if (!c.is_set) return "not set";
  if (c.source === "environment") return `from your environment (${c.masked})`;
  if (c.shadowed) return `saved, overridden by your environment (${c.masked})`;
  return `saved (${c.masked})`;
}

function statusClass(c: CredentialInfo): string {
  if (!c.is_set) return "missing";
  if (c.shadowed) return "warn";
  return "ok";
}
