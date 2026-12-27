import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { splitBlocks } from "./blocks";
import { Markdown } from "./markdown";
import { normalizeMath } from "./math";

const PROSE = "The pressure settles after some days, and the front moves on. ".repeat(10);
const REPLY = [
  "## Result",
  PROSE,
  "- one\n\n- two, after a blank line\n\n  and more of two",
  "1. first\n\n   ```julia\n   x = 1\n\n   y = 2\n   ```\n\n2. second",
  "```julia\nfor i in 1:3\n\nprintln(i)\n\nend\n```",
  "\\[\nq = 1\n\\]",
  "| a | b |\n|---|---|\n| 1 | 2 |",
  "> quoted\n\n> quoted again",
  PROSE,
  "---",
  "The end.",
].join("\n\n");

const html = (text: string) => render(<Markdown text={text} />).container.innerHTML.replace(/\n/g, "");

describe("splitBlocks", () => {
  it("renders as the whole text does, however far it has come", () => {
    for (let end = 1; end <= REPLY.length; end += 37) {
      const text = normalizeMath(REPLY.slice(0, end));
      const parts = splitBlocks(text, 1);
      expect(parts.join("")).toBe(text);
      const inner = (h: string) => h.replace(/^<div class="markdown">|<\/div>$/g, "");
      expect(parts.map((p) => inner(html(p))).join("")).toBe(inner(html(text)));
    }
    expect(splitBlocks(REPLY, 1).length).toBeGreaterThan(8);
  });

  it("keeps text whole where one block changes how another reads", () => {
    expect(splitBlocks(`See [it].\n\n${PROSE}\n\nMore.\n\n[it]: https://example.com`)).toHaveLength(1);
    expect(splitBlocks(`${PROSE}\n\n<!-- a\n\nb -->\n\nMore.`)).toHaveLength(1);
  });

  it("leaves what a reply has shown in place as more arrives", () => {
    const { container, rerender } = render(<Markdown text={`${PROSE}\n\nNext`} live />);
    const first = container.querySelector("p");
    rerender(<Markdown text={`${PROSE}\n\nNext comes a list:\n\n- a`} live />);
    expect(container.querySelector("p")).toBe(first);
    expect(container.querySelectorAll("p")[1].textContent).toBe("Next comes a list:");
  });
});
