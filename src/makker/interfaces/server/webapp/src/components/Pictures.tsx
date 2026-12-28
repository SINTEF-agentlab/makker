// The chat's pictures beside their place in the thread: small at the end of the
// line of the call that made each (hover for a larger look), and a viewer that
// shows one large with the others a step away.

import { useEffect, useState } from "react";
import { createPortal } from "react-dom";

import { useSel } from "../context";
import { ChevronLeft, ChevronRight, CloseIcon } from "../icons";
import { madePicture, type Step } from "../steps";
import { Dialog } from "./Dialog";

const SHOWN = 4; // thumbnails on one line; the rest are a count

/** The pictures these steps' calls made, small, for the end of their line. */
export function Thumbs({ steps }: { steps: Step[] }) {
  const pictures = useSel((s) => s.pictures);
  const view = useSel((s) => s.view);
  const [peek, setPeek] = useState<{ url: string; box: DOMRect } | null>(null);
  const mine = pictures.filter((p) => steps.some((step) => madePicture(step, p)));
  if (!mine.length) return null;
  const more = mine.length - SHOWN;
  return (
    <span className="thumbs">
      {mine.slice(0, SHOWN).map((p) => (
        <button
          key={p.url}
          className="thumb"
          aria-label={`View ${p.title}`}
          onClick={() => {
            setPeek(null);
            view(p.url);
          }}
          onMouseEnter={(e) => setPeek({ url: p.url, box: e.currentTarget.getBoundingClientRect() })}
          onMouseLeave={() => setPeek(null)}
        >
          <img src={p.url} alt="" loading="lazy" />
        </button>
      ))}
      {more > 0 ? (
        <button
          className="thumb more"
          aria-label={`View ${more} more pictures`}
          onClick={() => view(mine[SHOWN].url)}
        >
          +{more}
        </button>
      ) : null}
      {peek ? <Peek url={peek.url} box={peek.box} /> : null}
    </span>
  );
}

/** A larger look at the thumbnail under the pointer, on the side with more room. */
function Peek({ url, box }: { url: string; box: DOMRect }) {
  const above = box.top > window.innerHeight / 2;
  const place = above ? { bottom: window.innerHeight - box.top + 6 } : { top: box.bottom + 6 };
  const left = box.left < window.innerWidth / 2;
  const side = left ? { left: Math.max(8, box.left) } : { right: Math.max(8, window.innerWidth - box.right) };
  return createPortal(
    <img className="thumb-peek" src={url} alt="" style={{ ...side, ...place }} />,
    document.body,
  );
}

/** One picture large, and the chat's others with the arrows or the arrow keys. */
export function PictureViewer() {
  const pictures = useSel((s) => s.pictures);
  const viewing = useSel((s) => s.viewing);
  const view = useSel((s) => s.view);
  const openPicture = useSel((s) => s.openPicture);
  const index = pictures.findIndex((p) => p.url === viewing);

  useEffect(() => {
    if (index < 0) return;
    const onKey = (e: KeyboardEvent) => {
      const next = pictures[index + (e.key === "ArrowLeft" ? -1 : e.key === "ArrowRight" ? 1 : 0)];
      if (next && next.url !== viewing) view(next.url);
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [pictures, index, viewing, view]);

  if (index < 0) return null;
  const picture = pictures[index];
  const close = () => view(null);
  return (
    <Dialog className="viewer" label="Pictures" onClose={close}>
      <div className="viewer-head">
        <span className="grow">{picture.title}</span>
        {pictures.length > 1 ? (
          <span className="viewer-count">
            {index + 1} of {pictures.length}
          </span>
        ) : null}
        <button className="ghost" onClick={() => openPicture(picture)}>
          Open in panel
        </button>
        <button className="icon-btn" aria-label="Close" onClick={close}>
          <CloseIcon />
        </button>
      </div>
      <div className="viewer-stage">
        <button
          className="icon-btn"
          aria-label="Previous picture"
          disabled={index === 0}
          onClick={() => view(pictures[index - 1].url)}
        >
          <ChevronLeft />
        </button>
        <img src={picture.url} alt={picture.title} />
        <button
          className="icon-btn"
          aria-label="Next picture"
          disabled={index === pictures.length - 1}
          onClick={() => view(pictures[index + 1].url)}
        >
          <ChevronRight />
        </button>
      </div>
    </Dialog>
  );
}
