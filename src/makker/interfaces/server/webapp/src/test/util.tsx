import { render } from "@testing-library/react";
import type { ReactElement, ReactNode } from "react";

import type { SettingsListing, UserSettings } from "../api";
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
