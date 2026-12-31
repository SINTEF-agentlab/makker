// Inline SVG icons (no icon dependency). Each is a small presentational component.
import type { ViewKind } from "./store";

const stroke = {
  fill: "none",
  stroke: "currentColor",
  strokeWidth: 2,
  strokeLinecap: "round" as const,
  strokeLinejoin: "round" as const,
};

export function PlotIcon() {
  return (
    <svg viewBox="0 0 24 24" width="18" height="18" {...stroke}>
      <path d="M3 3v18h18" />
      <path d="M7 15l3-4 3 2 4-6" />
    </svg>
  );
}

export function ReportIcon() {
  return (
    <svg viewBox="0 0 24 24" width="18" height="18" {...stroke}>
      <path d="M6 2h9l5 5v15H6z" />
      <path d="M14 2v6h6M9 13h6M9 17h6" />
    </svg>
  );
}

export function FileIcon() {
  return (
    <svg viewBox="0 0 24 24" width="18" height="18" {...stroke}>
      <path d="M6 2h9l5 5v15H6z" />
      <path d="M14 2v6h6" />
    </svg>
  );
}

export function FolderIcon() {
  return (
    <svg viewBox="0 0 24 24" width="18" height="18" {...stroke}>
      <path d="M3 6h6l2 2.5h10V19H3z" />
    </svg>
  );
}

export function ImageIcon() {
  return (
    <svg viewBox="0 0 24 24" width="18" height="18" {...stroke}>
      <rect x="3" y="4" width="18" height="16" rx="2" />
      <circle cx="9" cy="10" r="1.6" />
      <path d="M21 16l-5-5L5 20" />
    </svg>
  );
}

/** A terminal: its prompt, and the line being written. */
export function ReplIcon() {
  return (
    <svg viewBox="0 0 24 24" width="18" height="18" {...stroke}>
      <rect x="3" y="4" width="18" height="16" rx="2" />
      <path d="M7 9.5l3 2.5-3 2.5M12.5 15H17" />
    </svg>
  );
}

/** A line of work that branches off, with an end of its own. */
export function SubagentIcon() {
  return (
    <svg viewBox="0 0 24 24" width="18" height="18" {...stroke}>
      <circle cx="6" cy="5" r="2" />
      <circle cx="18" cy="17" r="2" />
      <path d="M6 7v13M6 9c0 5 4 8 10 8" />
    </svg>
  );
}

export function KindIcon({ kind }: { kind: ViewKind }) {
  if (kind === "report" || kind === "page") return <ReportIcon />;
  if (kind === "image") return <ImageIcon />;
  if (kind === "file") return <FileIcon />;
  if (kind === "files") return <FolderIcon />;
  if (kind === "subagent") return <SubagentIcon />;
  if (kind === "repl") return <ReplIcon />;
  if (kind === "study") return <StudyIcon />;
  if (kind === "site") return <SiteIcon />;
  return <PlotIcon />;
}

export function SiteIcon() {
  return (
    <svg viewBox="0 0 24 24" width="15" height="15" {...stroke}>
      <circle cx="12" cy="12" r="9" />
      <path d="M3 12h18M12 3c5 5.5 5 12.5 0 18c-5-5.5-5-12.5 0-18" />
    </svg>
  );
}

/** A line with a branch: what was tried, and what the work went on with. */
export function StudyIcon() {
  return (
    <svg viewBox="0 0 24 24" width="15" height="15" {...stroke}>
      <path d="M7 6.5v11M7 8.5c0 4 2.5 4.5 8 4.5" />
      <circle cx="7" cy="4.5" r="2" />
      <circle cx="7" cy="19.5" r="2" />
      <circle cx="17" cy="13" r="2" />
    </svg>
  );
}

/** The assumptions: a list, each with its mark. */
export function AssumptionsIcon() {
  return (
    <svg viewBox="0 0 24 24" width="15" height="15" {...stroke}>
      <path d="M10 6.5h10M10 12h10M10 17.5h10" />
      <path d="M4 6.5h2M4 12h2M4 17.5h2" />
    </svg>
  );
}

/** The computer Makker runs on. */
export function MachineIcon() {
  return (
    <svg viewBox="0 0 24 24" width="15" height="15" {...stroke}>
      <rect x="3" y="4.5" width="18" height="12" rx="2" />
      <path d="M8.5 20h7M12 16.5V20" />
    </svg>
  );
}

export function SidebarIcon() {
  return (
    <svg viewBox="0 0 24 24" width="18" height="18" {...stroke}>
      <rect x="3" y="4.5" width="18" height="15" rx="3" />
      <path d="M9.5 4.5v15" />
    </svg>
  );
}

/** The session panel: items, each a square and two lines, for an inspector of
 *  what the session has and does. Not a pane's outline, which would read as the
 *  canvas beside it. */
export function SessionIcon() {
  return (
    <svg viewBox="0 0 24 24" width="18" height="18" {...stroke}>
      <rect x="3" y="4" width="6" height="6" rx="1.5" />
      <rect x="3" y="14" width="6" height="6" rx="1.5" />
      <path d="M13 5.5h8M13 9h5M13 15.5h8M13 19h5" />
    </svg>
  );
}

export function SkillsIcon() {
  return (
    <svg viewBox="0 0 24 24" width="16" height="16" {...stroke}>
      <path d="M4 19.5V5a2 2 0 012-2h13v15H6.5A2.5 2.5 0 004 20.5 2.5 2.5 0 006.5 23H19" />
      <path d="M8 7h7" />
    </svg>
  );
}

export function PlugIcon() {
  return (
    <svg viewBox="0 0 24 24" width="16" height="16" {...stroke}>
      <path d="M9 2v5M15 2v5M6 7h12v4a6 6 0 01-12 0zM12 17v5" />
    </svg>
  );
}

export function GearIcon() {
  return (
    <svg viewBox="0 0 24 24" width="16" height="16" {...stroke}>
      <circle cx="12" cy="12" r="3" />
      <path d="M19.4 15a1.65 1.65 0 00.33 1.82l.06.06a2 2 0 11-2.83 2.83l-.06-.06a1.65 1.65 0 00-2.8 1.17V21a2 2 0 01-4 0v-.09a1.65 1.65 0 00-2.87-1.1l-.06.06a2 2 0 11-2.83-2.83l.06-.06A1.65 1.65 0 003.09 14H3a2 2 0 010-4h.09a1.65 1.65 0 001.1-2.87l-.06-.06a2 2 0 112.83-2.83l.06.06A1.65 1.65 0 0010 3.09V3a2 2 0 014 0v.09a1.65 1.65 0 002.87 1.1l.06-.06a2 2 0 112.83 2.83l-.06.06A1.65 1.65 0 0020.91 10H21a2 2 0 010 4h-.09a1.65 1.65 0 00-1.51 1z" />
    </svg>
  );
}

export function SlidersIcon() {
  return (
    <svg viewBox="0 0 24 24" width="16" height="16" {...stroke}>
      <path d="M4 6h9M17 6h3M4 12h3M11 12h9M4 18h9M17 18h3" />
      <circle cx="15" cy="6" r="2" />
      <circle cx="9" cy="12" r="2" />
      <circle cx="15" cy="18" r="2" />
    </svg>
  );
}

export function LayersIcon() {
  return (
    <svg viewBox="0 0 24 24" width="16" height="16" {...stroke}>
      <path d="M12 3l9 5-9 5-9-5zM3 12.5l9 5 9-5M3 17l9 5 9-5" />
    </svg>
  );
}

export function ChipIcon() {
  return (
    <svg viewBox="0 0 24 24" width="16" height="16" {...stroke}>
      <rect x="6" y="6" width="12" height="12" rx="2" />
      <path d="M10 10h4v4h-4zM9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4" />
    </svg>
  );
}

export function PluginIcon() {
  return (
    <svg viewBox="0 0 24 24" width="16" height="16" {...stroke}>
      <path d="M21 8l-9-5-9 5v8l9 5 9-5zM3 8l9 5 9-5M12 13v8" />
    </svg>
  );
}

export function PlusIcon() {
  return (
    <svg viewBox="0 0 24 24" width="16" height="16" {...stroke}>
      <path d="M12 5v14M5 12h14" />
    </svg>
  );
}

export function ViewsIcon() {
  return (
    <svg viewBox="0 0 24 24" width="15" height="15" {...stroke}>
      <path d="M4 5h16v10H4zM2 19h20" />
    </svg>
  );
}

export function AttachIcon() {
  return (
    <svg viewBox="0 0 24 24" width="18" height="18" {...stroke}>
      <path d="M21 11.5l-8.5 8.5a5 5 0 01-7-7l8.5-8.5a3.3 3.3 0 014.7 4.7l-8.5 8.5a1.6 1.6 0 01-2.3-2.3l7.8-7.8" />
    </svg>
  );
}

export function ReturnIcon() {
  return (
    <svg viewBox="0 0 24 24" width="18" height="18" {...stroke}>
      <path d="M9 10l-5 5 5 5" />
      <path d="M20 4v7a4 4 0 0 1-4 4H4" />
    </svg>
  );
}

export function SendIcon() {
  return (
    <svg viewBox="0 0 24 24" width="20" height="20" {...stroke}>
      <path d="M12 19V5M6 11l6-6 6 6" />
    </svg>
  );
}

export function StopIcon() {
  return (
    <svg viewBox="0 0 24 24" width="14" height="14">
      <rect x="5" y="5" width="14" height="14" rx="2.5" fill="currentColor" />
    </svg>
  );
}

export function CloseIcon() {
  return (
    <svg viewBox="0 0 24 24" width="16" height="16" {...stroke}>
      <path d="M6 6l12 12M18 6L6 18" />
    </svg>
  );
}

export function BackIcon() {
  return (
    <svg viewBox="0 0 24 24" width="16" height="16" {...stroke}>
      <path d="M10 19l-7-7 7-7M3 12h13a5 5 0 015 5v2" />
    </svg>
  );
}

/** Makes the message box or the side panel large, or small again. */
export function ExpandIcon({ on }: { on: boolean }) {
  return (
    <svg viewBox="0 0 24 24" width="15" height="15" {...stroke}>
      {on ? <path d="M20 10h-6V4M4 14h6v6M14 10l7-7M10 14l-7 7" /> : <path d="M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7" />}
    </svg>
  );
}

export function PopoutIcon() {
  return (
    <svg viewBox="0 0 24 24" width="16" height="16" {...stroke}>
      <path d="M14 4h6v6M20 4l-9 9M19 14v5a1 1 0 01-1 1H6a1 1 0 01-1-1V7a1 1 0 011-1h5" />
    </svg>
  );
}

export function ChevronLeft() {
  return (
    <svg viewBox="0 0 24 24" width="16" height="16" {...stroke}>
      <path d="M15 6l-6 6 6 6" />
    </svg>
  );
}

export function ChevronRight() {
  return (
    <svg viewBox="0 0 24 24" width="14" height="14" {...stroke}>
      <path d="M9 6l6 6-6 6" />
    </svg>
  );
}

/** A figure at its own size inside the panel (the "scale" view mode). */
export function FitIcon() {
  return (
    <svg viewBox="0 0 24 24" width="16" height="16" {...stroke}>
      <rect x="3" y="4" width="18" height="16" rx="2" />
      <rect x="8" y="9" width="8" height="6" />
    </svg>
  );
}

/** A figure reflowed to the whole panel (the "fill" view mode). */
export function FillIcon() {
  return (
    <svg viewBox="0 0 24 24" width="16" height="16" {...stroke}>
      <rect x="3" y="4" width="18" height="16" rx="2" />
      <path d="M8 12h8M12 8v8" />
    </svg>
  );
}

/** Rebuild a dead view by re-running its recorded code. */
export function RegenerateIcon() {
  return (
    <svg viewBox="0 0 24 24" width="16" height="16" {...stroke}>
      <path d="M21 12a9 9 0 11-2.64-6.36" />
      <path d="M21 3v6h-6" />
    </svg>
  );
}

export function DownloadIcon() {
  return (
    <svg viewBox="0 0 24 24" width="16" height="16" {...stroke}>
      <path d="M12 4v11M7 10.5l5 5 5-5M5 20h14" />
    </svg>
  );
}

export function CheckIcon() {
  return (
    <svg viewBox="0 0 24 24" width="14" height="14" {...stroke}>
      <path d="M5 12l5 5 9-10" />
    </svg>
  );
}

/** Filled when the model is pinned to the top of the model menu. */
export function StarIcon({ filled }: { filled: boolean }) {
  return (
    <svg viewBox="0 0 24 24" width="14" height="14" {...stroke} fill={filled ? "currentColor" : "none"}>
      <path d="M12 3l2.7 5.6 6.1.8-4.5 4.2 1.1 6.1L12 16.8 6.6 19.7l1.1-6.1-4.5-4.2 6.1-.8z" />
    </svg>
  );
}

export function MoreIcon() {
  return (
    <svg viewBox="0 0 24 24" width="16" height="16" fill="currentColor">
      <circle cx="5" cy="12" r="1.7" />
      <circle cx="12" cy="12" r="1.7" />
      <circle cx="19" cy="12" r="1.7" />
    </svg>
  );
}

export function TrashIcon() {
  return (
    <svg viewBox="0 0 24 24" width="14" height="14" {...stroke}>
      <path d="M4 7h16M10 11v6M14 11v6M6 7l1 12a2 2 0 002 2h6a2 2 0 002-2l1-12M9 7V4h6v3" />
    </svg>
  );
}
