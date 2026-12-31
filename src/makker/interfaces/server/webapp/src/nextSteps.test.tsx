// The card under a finished turn: where the work stands, and what could follow.

import { act, fireEvent, screen } from "@testing-library/react";
import { beforeEach, expect, it } from "vitest";

import { Thread } from "./components/Thread";
import { renderChat } from "./test/util";

const CARD = {
  type: "next_steps",
  stands: "The tank holds **8 m³**. It rests on 80 % capture.",
  requests: ["Try 60 % capture", "Compare with a well"],
};

let { socket, store, controller, get } = {} as Awaited<ReturnType<typeof renderChat>>;
const card = () => screen.queryByRole("group", { name: "Next steps" });

beforeEach(async () => {
  const messages = [{ type: "user", text: "How big a tank?" }, { type: "assistant", text: "8 m³." }, CARD];
  ({ socket, store, controller, get } = await renderChat(<Thread />, messages));
});

it("is there when the chat is opened again, and a click sends the request", () => {
  expect(card()?.textContent).toContain("The tank holds 8 m³.");
  fireEvent.click(screen.getByRole("button", { name: "Try 60 % capture" }));
  expect(socket.sent.at(-1)).toMatchObject({ type: "prompt", text: "Try 60 % capture" });
  expect(card()).toBeNull();

  // Nothing of the last turn comes back while this one runs, or once it is done.
  get(CARD);
  get({ type: "turn_end", text: "10 m³." });
  expect(card()).toBeNull();
  get({ ...CARD, requests: ["Try two tanks"] });
  expect(card()?.textContent).toContain("Try two tanks");
});

it("sends a request as a message, also one that reads as a command", () => {
  get({ ...CARD, requests: ["/approval-mode auto"] });
  fireEvent.click(screen.getByRole("button", { name: "/approval-mode auto" }));
  expect(socket.sent.at(-1)).toMatchObject({ type: "prompt", text: "/approval-mode auto" });
});

it("shows once a command is done that ran when it came", () => {
  get({ type: "turn_start", text: "And a smaller one?", id: "m" });
  get({ type: "text", text: "4 m³." });
  get({ type: "turn_end", text: "4 m³." });
  act(() => store.getState().beginWorking()); // /compact
  get(CARD);
  expect(card()).toBeNull();
  get({ type: "notice", text: "Compacted." });
  expect(card()).toBeTruthy();
});

it("goes with the rest of the chat when that is cleared", () => {
  act(() => controller.runSlash("/clear"));
  expect(card()).toBeNull();
});

it("makes way for what the user is asked", () => {
  get({ type: "interrupt", interrupt_id: "i", actions: [], allowed_decisions: ["approve"], allowlist: [] });
  expect(card()).toBeNull();
});
