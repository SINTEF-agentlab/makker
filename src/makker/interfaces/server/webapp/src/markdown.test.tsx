import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { Markdown } from "./markdown";

describe("Markdown", () => {
  it("renders basic markdown", () => {
    const { container, getByText } = render(<Markdown text="**bold** and `code`" />);
    expect(container.querySelector("strong")?.textContent).toBe("bold");
    expect(container.querySelector("code")?.textContent).toBe("code");
    expect(getByText("bold")).toBeInTheDocument();
  });

  it("renders GFM tables", () => {
    const md = "| a | b |\n| - | - |\n| 1 | 2 |";
    const { container } = render(<Markdown text={md} />);
    expect(container.querySelector("table")).toBeInTheDocument();
    expect(container.querySelectorAll("td")).toHaveLength(2);
  });

  it("does not render raw HTML from model/tool output (no XSS)", () => {
    const evil = 'hi <script>alert(1)</script> <img src=x onerror="alert(1)">';
    const { container } = render(<Markdown text={evil} />);
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("img")).toBeNull();
    expect(container.textContent).toContain("hi");
  });

  it("opens links in a new tab safely", () => {
    const { container } = render(<Markdown text="[site](https://example.com)" />);
    const a = container.querySelector("a");
    expect(a?.getAttribute("href")).toBe("https://example.com");
    expect(a?.getAttribute("target")).toBe("_blank");
    expect(a?.getAttribute("rel")).toContain("noopener");
  });
});

describe("Markdown pictures", () => {
  const src = (text: string, sessionId?: string) =>
    render(<Markdown text={text} sessionId={sessionId} />).container.querySelector("img")?.getAttribute("src");

  it("fetches a linked file through the session", () => {
    expect(src("![rate](out/fopr.png)", "s1")).toBe("/sessions/s1/picture?path=out%2Ffopr.png");
    expect(src("![rate](/tmp/run/fopr.png)", "s1")).toBe("/sessions/s1/picture?path=%2Ftmp%2Frun%2Ffopr.png");
    expect(src("![rate](C:\\runs\\fopr.png)", "s1")).toBe("/sessions/s1/picture?path=C%3A%5Cruns%5Cfopr.png");
    expect(src("![rate](file:///tmp/fopr.png)", "s1")).toBe(
      "/sessions/s1/picture?path=file%3A%2F%2F%2Ftmp%2Ffopr.png",
    );
  });

  it("leaves a picture on the web as it is", () => {
    expect(src("![logo](https://example.com/logo.png)", "s1")).toBe("https://example.com/logo.png");
  });

  it("leaves the link alone outside a session", () => {
    expect(src("![rate](out/fopr.png)")).toBe("out/fopr.png");
  });
});

describe("Markdown math", () => {
  it("renders \\(…\\) as inline math, not raw source", () => {
    const { container } = render(<Markdown text={"So \\( x = \\frac{\\pi}{2} \\approx 1.5708 \\)."} />);
    const p = container.querySelector("p");
    expect(p?.querySelector("span.math .katex")).toBeInTheDocument();
    expect(p?.querySelector(".katex-display")).toBeNull();
    expect(container.querySelector(".katex-html")?.textContent).not.toContain("\\frac");
  });

  it("renders \\[…\\] and $$…$$ on their own lines as display math", () => {
    const md = "Darcy:\n\\[ q = -\\frac{k}{\\mu}\\nabla p \\]\nand\n\n$$E = mc^2$$";
    const { container } = render(<Markdown text={md} />);
    expect(container.querySelectorAll("div.math .katex-display")).toHaveLength(2);
    expect(container.querySelector("pre")).toBeNull();
  });

  it("keeps markdown out of math (no emphasis from underscores)", () => {
    const { container } = render(<Markdown text={"$a_1 + b_1 = c_1$"} />);
    expect(container.querySelector("em")).toBeNull();
    expect(container.querySelector(".katex")).toBeInTheDocument();
  });

  it("leaves prices, variables and code as text", () => {
    const md = "It costs $5 and $10. Set $HOME. Run `echo $x$`.\n\n```julia\nprintln(\"$a $b$\")\n```";
    const { container } = render(<Markdown text={md} />);
    expect(container.querySelector(".katex")).toBeNull();
    expect(container.textContent).toContain("It costs $5 and $10. Set $HOME.");
    expect(container.querySelector("p code")?.textContent).toBe("echo $x$");
    expect(container.querySelector("pre code")?.textContent).toContain('println("$a $b$")');
  });

  it("renders a ```math block as display math", () => {
    const { container } = render(<Markdown text={"```math\nx^2\n```"} />);
    expect(container.querySelector("div.math .katex-display")).toBeInTheDocument();
  });

  it("keeps a finished formula's DOM untouched as more text streams in", () => {
    const { container, rerender } = render(<Markdown text={"Let $x^2$ be"} live />);
    const before = container.querySelector(".katex");
    rerender(<Markdown text={"Let $x^2$ be the area, and \\( y"} live />);
    rerender(<Markdown text={"Let $x^2$ be the area, and \\( y \\) the"} live />);
    expect(container.querySelector(".katex")).toBe(before);
    expect(container.querySelectorAll(".katex")).toHaveLength(2);
  });

  it("holds the last complete form of a formula cut off mid-stream", () => {
    const { container, rerender } = render(<Markdown text={"$$\n\\frac{a}{b}"} live />);
    rerender(<Markdown text={"$$\n\\frac{a}{b} + \\frac{"} live />);
    expect(container.querySelector(".katex-error")).toBeNull();
    expect(container.querySelector(".katex-display")).toBeInTheDocument();
    // Once the reply is done, source that still does not parse shows as source.
    rerender(<Markdown text={"$$\n\\frac{a}{b} + \\frac{"} />);
    expect(container.querySelector(".katex-error")?.textContent).toBe("\\frac{a}{b} + \\frac{");
  });
});
