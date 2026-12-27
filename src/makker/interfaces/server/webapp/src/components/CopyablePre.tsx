// A block of code or output with a button that copies it.

import { useEffect, useRef, useState, type ReactNode } from "react";

import { copyText } from "../clipboard";

export function CopyablePre({ className, children }: { className?: string; children?: ReactNode }) {
  const ref = useRef<HTMLPreElement>(null);
  const [label, setLabel] = useState("Copy");
  useEffect(() => {
    if (label === "Copy") return;
    const timer = setTimeout(() => setLabel("Copy"), 1200);
    return () => clearTimeout(timer);
  }, [label]);
  return (
    <pre ref={ref} className={className} style={{ position: "relative" }}>
      {children}
      <button
        type="button"
        className="copy-btn"
        onClick={(e) => {
          e.stopPropagation();
          const code = ref.current?.querySelector("code") ?? ref.current;
          copyText(code?.textContent ?? "").then(
            () => setLabel("Copied"),
            () => setLabel("Not copied"),
          );
        }}
      >
        {label}
      </button>
    </pre>
  );
}
