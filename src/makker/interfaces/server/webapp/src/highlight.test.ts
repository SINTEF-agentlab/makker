import { describe, expect, it } from "vitest";

import { languageOf, tokenize, type Language } from "./highlight";

const classOf = (code: string, text: string, language: Language = "julia") =>
  tokenize(code, language).find((t) => t.text === text)?.cls;

describe("tokenize", () => {
  it("classifies keywords, types, macros, numbers, strings, comments", () => {
    expect(classOf("function f()", "function")).toBe("tok-kw");
    expect(classOf("x = Foo()", "Foo")).toBe("tok-type");
    expect(classOf("@time run()", "@time")).toBe("tok-mac");
    expect(classOf("n = 42", "42")).toBe("tok-num");
    expect(classOf('s = "hello"', '"hello"')).toBe("tok-str");
    expect(classOf("# a note", "# a note")).toBe("tok-com");
  });

  it("does not highlight keywords inside strings or comments", () => {
    const inString = tokenize('"function end"', "julia");
    expect(inString.some((t) => t.cls === "tok-kw")).toBe(false);
    expect(inString).toEqual([{ text: '"function end"', cls: "tok-str" }]);
  });

  it("round-trips the source exactly", () => {
    const code = 'using Foo\n@time x = bar(1, "y") # go';
    expect(tokenize(code, "julia").map((t) => t.text).join("")).toBe(code);
    const python = "@cache\ndef f(x):\n    '''doc'''\n    return x['a'] # go\n";
    expect(tokenize(python, "python").map((t) => t.text).join("")).toBe(python);
  });

  it("reads Python with Python's words and strings", () => {
    const code = "def fit(x):\n    '''The fit.'''\n    return None if x is 'a b' else Path(x)  # done";
    const cls = (text: string) => classOf(code, text, "python");
    expect([cls("def"), cls("return"), cls("None"), cls("is")]).toEqual(Array(4).fill("tok-kw"));
    expect([cls("'''The fit.'''"), cls("'a b'")]).toEqual(["tok-str", "tok-str"]);
    expect([cls("Path"), cls("# done")]).toEqual(["tok-type", "tok-com"]);
    // Julia's own words are plain there, and a transpose is not a string in Julia.
    expect(classOf("end = 1", "end", "python")).toBeUndefined();
    expect(tokenize("y = x' * x'", "julia").some((t) => t.cls === "tok-str")).toBe(false);
  });

  it("knows a file's language by its name, and a code block's by its tag", () => {
    expect([languageOf("src/fit.py"), languageOf("Run.JL"), languageOf("notes.md")]).toEqual([
      "python", "julia", undefined,
    ]);
    expect([languageOf("python"), languageOf("julia"), languageOf("bash")]).toEqual([
      "python", "julia", undefined,
    ]);
  });
});
