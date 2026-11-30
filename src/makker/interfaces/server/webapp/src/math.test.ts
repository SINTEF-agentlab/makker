import { describe, expect, it } from "vitest";

import { normalizeMath, renderTex } from "./math";

describe("normalizeMath delimiters", () => {
  it("turns \\(…\\) into inline math", () => {
    expect(normalizeMath("so \\( x = \\frac{\\pi}{2} \\approx 1.5708 \\) here")).toBe(
      "so $$ x = \\frac{\\pi}{2} \\approx 1.5708 $$ here",
    );
  });

  it("turns $…$ into inline math", () => {
    expect(normalizeMath("with $a_1 + b_1$ and $x$.")).toBe("with $$a_1 + b_1$$ and $$x$$.");
  });

  it("makes \\[…\\] alone on its line a display block", () => {
    expect(normalizeMath("Darcy:\n\\[ q = -\\frac{k}{\\mu}\\nabla p \\]\nwhere")).toBe(
      "Darcy:\n$$\nq = -\\frac{k}{\\mu}\\nabla p\n$$\nwhere",
    );
    expect(normalizeMath("\\[\nE = mc^2\n\\]")).toBe("$$\nE = mc^2\n$$");
  });

  it("makes $$…$$ alone on its line a display block", () => {
    expect(normalizeMath("$$E = mc^2$$")).toBe("$$\nE = mc^2\n$$");
  });

  it("keeps display math in a list item or quote inside it", () => {
    expect(normalizeMath("1. Darcy:\n   \\[ q = -k \\nabla p \\]")).toBe(
      "1. Darcy:\n   $$\n   q = -k \\nabla p\n   $$",
    );
    expect(normalizeMath("- \\[ x \\]")).toBe("- $$\n  x\n  $$");
    expect(normalizeMath("> \\[ x \\]")).toBe("> $$\n> x\n> $$");
  });

  it("keeps display delimiters mid-line inline", () => {
    expect(normalizeMath("so \\[x\\] holds")).toBe("so $$x$$ holds");
    expect(normalizeMath("$$x$$ and more")).toBe("$$x$$ and more");
  });

  it("leaves a $$ block on lines of its own as it is", () => {
    const md = "$$\n\\begin{aligned} a &= b \\\\[2pt] c &= \\$5 \\end{aligned}\n$$";
    expect(normalizeMath(md)).toBe(md);
  });

  it("keeps TeX line breaks inside \\[…\\]", () => {
    expect(normalizeMath("\\[ a \\\\ b \\]")).toBe("$$\na \\\\ b\n$$");
  });
});

describe("normalizeMath leaves non-math alone", () => {
  it.each([
    "It costs $5 and $10.",
    "Between $1,000-$2,000 a month.",
    "Pay $5/month or $50/year",
    "Set $HOME and $PATH first.",
    "Prices: $5, $6",
    "A lone $ sign",
    "Escaped \\$5 and \\$x\\$",
    "Not math: \\(unclosed",
    "Arrays \\[ start\n\nhere \\]",
    "plain text, no math",
  ])("%s", (md) => {
    expect(normalizeMath(md)).toBe(md);
  });

  it("does not touch code spans", () => {
    const md = "Use `$x$`, `\\(y\\)`, ``a ` $z$`` and `C:\\Users\\` then $w$";
    expect(normalizeMath(md)).toBe(
      "Use `$x$`, `\\(y\\)`, ``a ` $z$`` and `C:\\Users\\` then $$w$$",
    );
  });

  it("does not touch fenced code", () => {
    const md = [
      "```julia",
      'println("$x and $y$")',
      "s = \"\\(a\\) \\[b\\]\"",
      "```",
      "~~~sh",
      "echo $HOME$PATH",
      "~~~",
      "after $x$",
    ].join("\n");
    expect(normalizeMath(md)).toBe(md.replace("after $x$", () => "after $$x$$"));
  });

  it("treats an unclosed fence as code to the end", () => {
    const md = "```julia\nx = $a$";
    expect(normalizeMath(md)).toBe(md);
  });

  it("escapes a stray $$ so it cannot pair with later math", () => {
    expect(normalizeMath("a $$ b\n\nthen $x$")).toBe("a \\$\\$ b\n\nthen $$x$$");
  });
});

describe("normalizeMath while streaming", () => {
  it("opens a display block for unclosed display math on its own line", () => {
    expect(normalizeMath("Darcy:\n\\[ q = -\\frac{k}{")).toBe("Darcy:\n$$\nq = -\\frac{k}{");
    expect(normalizeMath("$$E = m")).toBe("$$\nE = m");
  });

  it("leaves unclosed inline math as text until it closes", () => {
    expect(normalizeMath("so \\( x = \\frac{")).toBe("so \\( x = \\frac{");
    expect(normalizeMath("so $x = \\frac{")).toBe("so $x = \\frac{");
  });
});

describe("renderTex", () => {
  it("renders KaTeX and flags source that does not parse", () => {
    expect(renderTex("x^2", false)).toMatchObject({ ok: true });
    expect(renderTex("x^2", false).html).toContain('class="katex"');
    expect(renderTex("\\frac{a}{", true)).toMatchObject({ ok: false });
  });

  it("does not trust links in TeX", () => {
    const { html } = renderTex("\\href{javascript:alert(1)}{x}", false);
    expect(html).not.toMatch(/<a\b|href=/);
  });
});
