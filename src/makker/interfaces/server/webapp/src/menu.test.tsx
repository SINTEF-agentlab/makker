import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it } from "vitest";

import { MenuButton, MenuItem } from "./components/Menu";

it("stays open while the page scrolls elsewhere, and closes when its button scrolls away", () => {
  const menu = () => (
    <MenuButton className="b" menuLabel="Mode" items={() => <MenuItem onClick={() => {}}>Ask</MenuItem>}>
      Mode
    </MenuButton>
  );
  render(
    <div>
      <div data-testid="thread" />
      <div data-testid="bar">{menu()}</div>
    </div>,
  );
  const open = () => fireEvent.click(screen.getByRole("button", { name: "Mode" }));

  // A thread that follows a reply scrolls on every word of it.
  open();
  fireEvent.scroll(screen.getByTestId("thread"));
  expect(screen.queryByRole("menu")).not.toBeNull();
  // The menu does not follow its button.
  fireEvent.scroll(screen.getByTestId("bar"));
  expect(screen.queryByRole("menu")).toBeNull();
  open();
  fireEvent.scroll(document);
  expect(screen.queryByRole("menu")).toBeNull();
});
