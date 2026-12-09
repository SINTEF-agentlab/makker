// A small, dependency-free tokenizer for the code shown in tool cards, replies
// and the file view. It splits comments/strings/macros/numbers/words so nothing
// is highlighted inside a string or comment; good enough for display (not a real
// parser). Returns tokens the React layer renders as styled spans — no HTML, so
// no escaping concerns. Julia and Python share every token shape but their
// strings, comments and keywords, so a language is those three.

/** A token class is a CSS class; `undefined` means plain text. */
export type TokenClass = "tok-com" | "tok-str" | "tok-mac" | "tok-num" | "tok-kw" | "tok-type";

export interface Token {
  text: string;
  cls?: TokenClass;
}

export type Language = "julia" | "python";

const words = (list: string) => new Set(list.split(" "));
const REST = /(@[A-Za-z_]\w*)|(\b\d+\.?\d*(?:[eE][+-]?\d+)?\b)|([A-Za-z_]\w*!?)/.source;
const grammar = (comment: string, string: string, keywords: string) => ({
  token: new RegExp(`(${comment})|(${string})|${REST}`, "g"),
  keywords: words(keywords),
});

const LANGUAGES = {
  julia: grammar(
    /#=[\s\S]*?=#|#[^\n]*/.source,
    /"""[\s\S]*?"""|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])'/.source,
    "function end if else elseif for while do return break continue using import export " +
      "struct mutable abstract primitive const global local let begin module macro quote " +
      "try catch finally where in isa true false nothing missing",
  ),
  python: grammar(
    /#[^\n]*/.source,
    /"""[\s\S]*?"""|'''[\s\S]*?'''|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'/.source,
    "def class if elif else for while return break continue import from as with try " +
      "except finally raise assert lambda yield pass global nonlocal del in is not and " +
      "or async await match case True False None",
  ),
};

/** The language of a file by its name, or of a code block by its tag, when we colour it. */
export function languageOf(name: string): Language | undefined {
  const tag = name.toLowerCase().split(".").pop();
  if (tag === "jl" || tag === "julia") return "julia";
  return tag === "py" || tag === "python" ? "python" : undefined;
}

export function tokenize(code: string, language: Language): Token[] {
  const { token, keywords } = LANGUAGES[language];
  const tokens: Token[] = [];
  let last = 0;
  let m: RegExpExecArray | null;
  token.lastIndex = 0;
  const plain = (text: string) => {
    if (text) tokens.push({ text });
  };
  while ((m = token.exec(code))) {
    plain(code.slice(last, m.index));
    last = token.lastIndex;
    if (m[1]) tokens.push({ text: m[1], cls: "tok-com" });
    else if (m[2]) tokens.push({ text: m[2], cls: "tok-str" });
    else if (m[3]) tokens.push({ text: m[3], cls: "tok-mac" });
    else if (m[4]) tokens.push({ text: m[4], cls: "tok-num" });
    else if (keywords.has(m[5])) tokens.push({ text: m[5], cls: "tok-kw" });
    else if (/^[A-Z]/.test(m[5])) tokens.push({ text: m[5], cls: "tok-type" });
    else plain(m[5]);
  }
  plain(code.slice(last));
  return tokens;
}
