// The project folder as a tree in the side panel. A folder is listed when it
// is opened, and a file opens in the file view, as a link in a reply does.

import { useEffect, useRef, useState } from "react";

import { useSel } from "../context";
import { ChevronRight } from "../icons";
import { fileAddress } from "../markdown";
import type { PanelProps } from "./registry";

interface Entry {
  name: string;
  dir: boolean;
  /** Written since the session started. */
  changed: boolean;
}

interface Listing {
  entries: Entry[];
  /** How many entries the folder has beyond the ones sent. */
  more: number;
  problem?: string;
}

function Folder({ url, dir, listedAt, onOpen }: {
  url: string;
  dir: string;
  /** Changes when the folder should be listed again. */
  listedAt: string;
  onOpen: (path: string, name: string) => void;
}) {
  const [listing, setListing] = useState<Listing | null>(null);
  const [open, setOpen] = useState<ReadonlySet<string>>(() => new Set());
  useEffect(() => {
    let gone = false;
    const show = (listed: Listing) => {
      if (!gone) setListing(listed);
    };
    const failed = (problem: string) => show({ entries: [], more: 0, problem });
    fetch(`${url}?dir=${encodeURIComponent(dir)}`, { cache: "no-store" })
      .then(async (reply) => {
        const said = await reply.json().catch(() => null);
        if (reply.ok && said) show(said);
        else failed(said?.detail || `The folder could not be listed (${reply.status}).`);
      })
      .catch(() => failed("The folder could not be listed."));
    return () => {
      gone = true;
    };
  }, [url, dir, listedAt]);
  if (listing === null) return null;
  const toggle = (name: string) =>
    setOpen((was) => {
      const now = new Set(was);
      if (!now.delete(name)) now.add(name);
      return now;
    });
  return (
    <ul className="file-tree">
      {listing.entries.map((entry) => {
        const path = dir ? `${dir}/${entry.name}` : entry.name;
        const isOpen = entry.dir && open.has(entry.name);
        return (
          <li key={entry.name}>
            <button
              className="file-row"
              aria-expanded={entry.dir ? isOpen : undefined}
              onClick={() => (entry.dir ? toggle(entry.name) : onOpen(path, entry.name))}
            >
              <span className={`file-twist${isOpen ? " open" : ""}`}>{entry.dir ? <ChevronRight /> : null}</span>
              <span className="file-name">{entry.name}</span>
              {entry.changed ? <span className="file-changed" title="Changed since this session started" /> : null}
            </button>
            {isOpen ? <Folder url={url} dir={path} listedAt={listedAt} onOpen={onOpen} /> : null}
          </li>
        );
      })}
      {listing.problem ? <li className="file-note">{listing.problem}</li> : null}
      {!listing.problem && listing.entries.length === 0 ? <li className="file-note">Empty</li> : null}
      {listing.more ? <li className="file-note">and {listing.more} more</li> : null}
    </ul>
  );
}

export function FilesPanel({ view, active, reloadToken, onLoaded }: PanelProps) {
  const sessionId = useSel((s) => s.sessionId);
  const openFile = useSel((s) => s.openFile);
  // The agent writes files as it works, so the open folders are listed again
  // when a turn starts and when it ends or waits for the user.
  const busy = useSel((s) => s.busy);
  const report = useRef(onLoaded);
  report.current = onLoaded;
  useEffect(() => report.current(), [reloadToken]);
  if (!sessionId) return null;
  return (
    // Hidden, not unmounted, behind another tab: the open folders stay open.
    <div className="canvas-file" hidden={!active}>
      <Folder
        url={view.url}
        dir=""
        listedAt={`${reloadToken}:${busy}`}
        onOpen={(path, name) => openFile(fileAddress(sessionId, path), name)}
      />
    </div>
  );
}
