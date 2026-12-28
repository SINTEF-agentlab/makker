import { act, render } from "@testing-library/react";
import type { ReactElement, ReactNode } from "react";
import { vi } from "vitest";

import { api, type SettingsListing, type UserSettings } from "../api";
import { SessionProvider } from "../context";
import { Controller } from "../controller";
import { createSessionStore } from "../store";

/** Render UI wrapped in a fresh store + controller (no network, no socket).
 *  The provider rides in `wrapper`, so testing-library's `rerender` keeps it. */
export function renderWithStore(ui: ReactElement) {
  const store = createSessionStore();
  const controller = new Controller(store);
  const wrapper = ({ children }: { children: ReactNode }) => (
    <SessionProvider value={{ store, controller }}>{children}</SessionProvider>
  );
  const utils = render(ui, { wrapper });
  return { store, controller, ...utils };
}

/** The settings as the server lists them: nothing saved, but for `user`. */
export function settingsListing(user: Partial<UserSettings> = {}): SettingsListing {
  const unset = <T,>(value: T) => ({ value: null, default: value, set_by: null });
  return {
    file: "/state/config.toml",
    cores: 8,
    user: {
      model: unset("openai:gpt-6"),
      approval_mode: unset("ask"),
      compact_at: unset(85),
      julia_threads: unset<number | string>(7),
      job_cores: unset(8),
      max_live_sessions: unset(4),
      update_check: unset(true),
      next_steps: unset(true),
      computer_use: unset(false),
      ...user,
    },
    programs: [{ name: "flow", used_by: ["OPM Flow"], path: null, saved: null, project: null }],
    project: {
      folder: "/work/study",
      file: "/work/study/.makker/config.toml",
      model: unset("openai:gpt-6"),
      python: unset(true),
      python_for: [],
      sysimage: null,
      start_model: "openai:gpt-6",
    },
  };
}

/** A WebSocket the test opens, feeds and reads by hand. */
export class FakeSocket {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSED = 3;
  static all: FakeSocket[] = [];
  readyState = FakeSocket.CONNECTING;
  sent: Record<string, unknown>[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((e: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;

  constructor(public url: string) {
    FakeSocket.all.push(this);
  }

  send(data: string): void {
    const msg = JSON.parse(data);
    if (msg.type !== "pages") this.sent.push(msg); // said on every connection
  }

  close(): void {
    this.readyState = FakeSocket.CLOSED;
  }

  connect(): void {
    this.readyState = FakeSocket.OPEN;
    this.onopen?.();
  }

  receive(msg: unknown): void {
    this.onmessage?.({ data: JSON.stringify(msg) });
  }

  drop(): void {
    this.readyState = FakeSocket.CLOSED;
    this.onclose?.();
  }
}

/** The first message of a session nothing runs in. */
export const IDLE = { type: "snapshot", messages: [], turn: [], busy: false, model: null };

/** Render `ui` on a chat that has been opened, with the messages it has. `get` has the page
 *  receive one more from the server. */
export async function renderChat(ui: ReactElement, messages: unknown[] = []) {
  FakeSocket.all = [];
  vi.stubGlobal("WebSocket", FakeSocket);
  vi.spyOn(api, "createSession").mockResolvedValue({ session_id: "s1" });
  const page = renderWithStore(ui);
  await act(() => page.controller.startSession());
  const [socket] = FakeSocket.all;
  const get = (msg: Record<string, unknown>) => act(() => socket.receive(msg));
  act(() => socket.connect());
  get({ ...IDLE, messages });
  return { ...page, socket, get };
}
