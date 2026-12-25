// Reading why the server refused a request, for the controller and its parts.

import { ApiError } from "./api";
import { capitalize } from "./format";
import type { CredentialPrompt } from "./store";

export const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

/** The credential prompt carried by a `credential_required` API error, or null. */
export function credentialRequiredOf(e: unknown): CredentialPrompt | null {
  if (!(e instanceof ApiError) || !e.detail || typeof e.detail !== "object") return null;
  const d = e.detail as Record<string, unknown>;
  if (d.error !== "credential_required") return null;
  return {
    provider: String(d.provider ?? ""),
    label: String(d.label ?? ""),
    env_var: String(d.env_var ?? ""),
  };
}

/** A useful server-provided refusal when one exists, with a stable fallback for
 * transport errors and non-string structured responses. */
export function failureMessage(e: unknown, fallback: string): string {
  // The server words a refusal to follow on from "could not": shown on its own, a
  // sentence. A structured refusal carries its sentence as `message`.
  const detail = e instanceof ApiError ? e.detail : null;
  const said = typeof detail === "string" ? detail : (detail as { message?: unknown } | null)?.message;
  if (typeof said === "string" && said.trim()) return capitalize(said);
  if (e instanceof Error && e.message.trim()) return e.message;
  return fallback;
}
