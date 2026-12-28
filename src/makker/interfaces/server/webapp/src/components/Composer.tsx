// The composer: the message box plus its keyboard-driven slash-command menu, prompt
// history (↑/↓), and file attach, with the model and context controls below it. Enter
// sends (on a touch screen it starts a new line, and the button sends); a return key
// shows once there is something to send, and a stop button while a turn runs. What is
// sent meanwhile waits above the box (``Queue``). The box grows with its text to a
// share of the window, and from there a button makes it tall. A long paste stays a
// line of its own above the text.

import { Fragment, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";

import { unanswered } from "../ask";
import { SLASH_COMMANDS, callableSkills, isCommand, type SlashCommand } from "../slash";
import { useController, useSel } from "../context";
import { ApprovalModeControl } from "./ApprovalMode";
import { ContextMeter } from "./Context";
import { ModelControl } from "./Models";
import { ProjectChip } from "./Projects";
import { Queue } from "./Queue";
import { SendButton } from "./Send";
import { cleanPaste, isLongPaste, NO_DRAFT, readDraft, sizeOf, writeDraft } from "../draft";
import { AttachIcon, CloseIcon, ExpandIcon, FileIcon, StopIcon } from "../icons";
import { isTouch } from "../screen";
import { replyDecision } from "../store";

type MenuEntry = SlashCommand & { skill?: boolean };

/** Whether a key is part of a word being composed (Japanese, Chinese), which has its own Enter
 *  and arrows. Safari has ended it by the time of the Enter that does, and marks that one 229. */
export const composing = (e: React.KeyboardEvent) => e.nativeEvent.isComposing || e.keyCode === 229;

export function Composer() {
  const controller = useController();
  const busy = useSel((s) => s.busy);
  const contextOpen = useSel((s) => s.contextView.open);
  const pending = useSel((s) => s.pending);
  const underWay = busy || pending !== null; // one that waits for the user can be stopped too
  const skillsListing = useSel((s) => s.skills);

  const [draft, setDraft] = useState(readDraft);
  const { text: value, pastes } = draft;
  const setValue = (text: string) => setDraft((d) => ({ ...d, text }));
  const [slashIndex, setSlashIndex] = useState(0);
  const [tall, setTall] = useState(false);
  const [overflows, setOverflows] = useState(false);

  const textarea = useRef<HTMLTextAreaElement>(null);
  const slashMenu = useRef<HTMLDivElement>(null);
  const fileInput = useRef<HTMLInputElement>(null);

  // Commands, then the skills a message can call up by name.
  const menuEntries = useMemo<MenuEntry[]>(
    () => [
      ...SLASH_COMMANDS,
      ...callableSkills(skillsListing).map((s) => ({
        name: `/${s.name}`,
        desc: s.description,
        skill: true,
      })),
    ],
    [skillsListing],
  );
  const slashItems = useMemo<MenuEntry[]>(
    () =>
      value.startsWith("/") && !/\s/.test(value)
        ? menuEntries.filter((c) => c.name.startsWith(value))
        : [],
    [value, menuEntries],
  );
  const slashOpen = slashItems.length > 0;

  // Keep the highlighted entry in view as the arrow keys move through a long menu.
  useEffect(() => {
    slashMenu.current?.querySelector(".slash-item.active")?.scrollIntoView?.({ block: "nearest" });
  }, [slashIndex, slashOpen]);

  // Only a hint that says something: an empty box needs no label. Not `undefined`:
  // Safari does not draw a hint given to a box that had none.
  const asked = unanswered(pending?.asking) !== null;
  const placeholder =
    pending && !asked && replyDecision(pending.allowed) ? "Tell the agent what to do instead…" : "";

  // The box is as high as its text, up to what the stylesheet allows. Its shell keeps
  // its size while the text is measured, or the chat above would jump.
  const fit = () => {
    const el = textarea.current;
    const shell = el?.parentElement;
    if (!el || !shell) return;
    shell.style.height = `${shell.offsetHeight}px`;
    el.style.height = "auto";
    const needed = el.scrollHeight;
    el.style.height = tall ? "" : `${needed}px`;
    shell.style.height = "";
    setOverflows(needed > el.clientHeight + 1);
  };
  useLayoutEffect(fit, [value, tall]);
  // The same text needs more lines in a narrower box, and a lower window allows fewer.
  const refit = useRef(fit);
  refit.current = fit;
  useEffect(() => {
    const again = () => refit.current();
    const watch = new ResizeObserver(again);
    if (textarea.current) watch.observe(textarea.current);
    window.addEventListener("resize", again);
    return () => {
      watch.disconnect();
      window.removeEventListener("resize", again);
    };
  }, []);

  useEffect(() => writeDraft(draft), [draft]);

  // An uploaded file's path (from the attach button or a drag-drop) is appended to
  // the message box through this sink, so the user can reference it in their prompt.
  useEffect(() => {
    controller.setComposerSink(
      (t) => {
        setDraft((d) => ({ ...d, text: d.text + (d.text && !/\s$/.test(d.text) ? " " : "") + t + " " }));
        textarea.current?.focus();
      },
      // A message that waited comes back unsent, ahead of what has been typed since.
      (back) => {
        setDraft((d) => ({
          text: [back.text, d.text].filter((t) => t.trim()).join("\n\n"),
          pastes: [...back.pastes, ...d.pastes],
        }));
        textarea.current?.focus();
      },
    );
    return () => controller.setComposerSink(null);
  }, [controller]);

  const focus = () => textarea.current?.focus();

  const canSend = !!value.trim() || pastes.length > 0;
  const command = isCommand(value, callableSkills(skillsListing));
  const submit = (after = false) => {
    if (!canSend || !controller.send(value, pastes, after)) return;
    setTall(false);
    // A command leaves what was pasted for the message to come.
    if (command) setValue("");
    else setDraft(NO_DRAFT);
  };

  const onPaste = (e: React.ClipboardEvent<HTMLTextAreaElement>) => {
    const { files } = e.clipboardData;
    // Cells copied from a spreadsheet are a picture too: there the text is meant.
    const [text, html] = ["text/plain", "text/html"].map((kind) => e.clipboardData.getData(kind));
    if (files.length && !(text && html)) {
      e.preventDefault();
      onAttach(files);
      return;
    }
    const pasted = cleanPaste(text);
    if (!isLongPaste(pasted)) return;
    e.preventDefault();
    // It takes the place of what is selected. The browser takes that out where it can,
    // so that its undo brings it back.
    const { selectionStart, selectionEnd } = e.currentTarget;
    if (selectionStart !== selectionEnd && !document.execCommand?.("delete")) {
      setDraft((d) => ({ ...d, text: d.text.slice(0, selectionStart) + d.text.slice(selectionEnd) }));
    }
    setDraft((d) => ({ ...d, pastes: [...d.pastes, pasted] }));
  };

  /** Move pasted text into the message, where it can be read and changed. */
  const unfold = (index: number) => {
    const before = value.trim() ? value.trimEnd() + "\n\n" : "";
    setDraft({ text: before + pastes[index], pastes: pastes.filter((_, i) => i !== index) });
    requestAnimationFrame(() => {
      const el = textarea.current;
      if (!el) return;
      el.focus();
      el.setSelectionRange(before.length, before.length);
      if (!before) el.scrollTop = 0;
    });
  };

  const completeSlash = (cmd: MenuEntry) => {
    setValue(cmd.name + (cmd.hint || cmd.skill ? " " : ""));
    focus();
  };

  const recall = (dir: -1 | 1) => {
    const next = controller.recall(dir, draft);
    if (next == null) return false;
    setDraft(next);
    requestAnimationFrame(() => {
      const el = textarea.current;
      if (el) el.setSelectionRange(el.value.length, el.value.length);
    });
    return true;
  };

  const atStart = () =>
    textarea.current?.selectionStart === 0 && textarea.current?.selectionEnd === 0;

  const atEnd = () => {
    const el = textarea.current;
    return !!el && el.selectionStart === el.value.length && el.selectionEnd === el.value.length;
  };

  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (composing(e)) return;
    if (e.key === "Escape") {
      // With the context view open, Escape closes that and the turn runs on.
      if (underWay && !contextOpen) return controller.stop();
      return;
    }
    if (slashOpen) {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        return setSlashIndex((i) => (i + 1) % slashItems.length);
      }
      if (e.key === "ArrowUp") {
        e.preventDefault();
        return setSlashIndex((i) => (i - 1 + slashItems.length) % slashItems.length);
      }
      const highlighted = slashItems[Math.min(slashIndex, slashItems.length - 1)];
      if (e.key === "Tab") {
        e.preventDefault();
        return completeSlash(highlighted);
      }
      if (e.key === "Enter") {
        e.preventDefault();
        // A fully-typed command runs; a partial one completes to the highlighted item.
        if (menuEntries.some((c) => c.name === value.trim())) return submit(e.ctrlKey || e.metaKey);
        return completeSlash(highlighted);
      }
    } else if (e.key === "ArrowUp" && atStart()) {
      if ((!value && !pastes.length && controller.editLastQueued()) || recall(-1)) e.preventDefault();
      return;
    } else if (e.key === "ArrowDown" && atEnd()) {
      // Only recall forward from the end of the draft, mirroring ArrowUp-at-start,
      // so pressing Down to move the cursor within a draft never clobbers it.
      if (recall(1)) e.preventDefault();
      return;
    }
    if (e.key === "Enter" && !e.shiftKey && (!isTouch() || e.metaKey || e.ctrlKey)) {
      e.preventDefault();
      // On a touch screen these keys are what sends at all.
      submit(!isTouch() && (e.ctrlKey || e.metaKey));
    }
  };

  const onAttach = (files: FileList | null) => {
    if (!files) return;
    for (const f of Array.from(files)) void controller.upload(f); // sink appends the path
  };

  return (
    <footer className="composer-wrap">
      {slashOpen ? (
        <div className="slash-menu" ref={slashMenu}>
          {slashItems.map((c, i) => (
            <Fragment key={c.name}>
              {c.skill && !slashItems[i - 1]?.skill ? <div className="slash-head">Skills</div> : null}
              <div
                className={`slash-item${c.skill ? " skill" : ""}${i === Math.min(slashIndex, slashItems.length - 1) ? " active" : ""}`}
                onClick={() => completeSlash(c)}
              >
                <span className="slash-name">{c.name + (c.hint ? " " + c.hint : "")}</span>
                <span className="slash-desc">{c.desc}</span>
              </div>
            </Fragment>
          ))}
        </div>
      ) : null}
      <Queue />
      <div className={`composer${tall ? " tall" : ""}`}>
        {pastes.length ? (
          <div className="pastes">
            {pastes.map((text, i) => (
              <div className="paste" key={i}>
                <button
                  className="paste-open"
                  title="Edit in the message"
                  aria-label={`Pasted text, ${sizeOf(text)}: edit in the message`}
                  onClick={() => unfold(i)}
                >
                  <FileIcon />
                  <span className="paste-start">{text.trimStart().split("\n", 1)[0].slice(0, 200)}</span>
                  <span className="paste-size">{sizeOf(text)}</span>
                </button>
                <button
                  className="paste-drop"
                  title="Remove"
                  aria-label="Remove the pasted text"
                  onClick={() => {
                    setDraft({ ...draft, pastes: pastes.filter((_, j) => j !== i) });
                    focus();
                  }}
                >
                  <CloseIcon />
                </button>
              </div>
            ))}
          </div>
        ) : null}
        <button
          className="attach"
          title="Attach a file"
          aria-label="Attach a file"
          onClick={() => fileInput.current?.click()}
        >
          <AttachIcon />
        </button>
        <input
          ref={fileInput}
          type="file"
          hidden
          multiple
          onChange={(e) => {
            onAttach(e.target.files);
            e.target.value = "";
          }}
        />
        <textarea
          ref={textarea}
          rows={1}
          aria-label="Message"
          placeholder={placeholder}
          value={value}
          onChange={(e) => {
            if (!value) controller.startedTyping();
            setValue(e.target.value);
            setSlashIndex(0);
          }}
          onKeyDown={onKeyDown}
          onPaste={onPaste}
        />
        <div className="composer-keys">
          {tall || overflows ? (
            <button
              className="tall-key"
              title={tall ? "Smaller" : "Larger"}
              aria-label="Larger message box"
              aria-pressed={tall}
              onClick={() => {
                setTall(!tall);
                focus();
              }}
            >
              <ExpandIcon on={tall} />
            </button>
          ) : null}
          {canSend || underWay ? (
            <div className="send-keys">
              {canSend ? (
                <SendButton
                  choose={busy && !command}
                  now={pending && !asked ? "Send as the answer" : "Send at the next step"}
                  send={submit}
                />
              ) : null}
              {underWay ? (
                <button className="send" aria-label="Stop" onClick={() => controller.stop()}>
                  <StopIcon />
                </button>
              ) : null}
            </div>
          ) : null}
        </div>
      </div>
      <div className="composer-foot">
        <ProjectChip />
        <ModelControl />
        <ApprovalModeControl />
        <ContextMeter />
      </div>
    </footer>
  );
}
