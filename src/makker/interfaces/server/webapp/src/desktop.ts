// The desktop app around this page, where it runs in one (desktop/ in the
// repository). It adds what a browser does not let a page do.

/** A newer app than this one, for the user to install. */
export interface NewerApp {
  version: string;
  /** Its installer. */
  url: string;
}

export interface Desktop {
  /** The other machine that Makker runs on, or null where it runs on this computer. */
  machine: string | null;
  /** Whether websites open beside the chat: not where the system leaves them no sandbox. */
  sites: boolean;
  /** Brings the window to the user, also where it is minimised. */
  reveal(): void;
  /** Shows a menu of the machines to work on. */
  showPlaces(): void;
  /** The system's folder dialog, which says what the folder is for: its path, or null
   *  when the dialog was closed. It knows the folders of this computer only, so there is
   *  none on another machine. */
  pickFolder?(ask: string, action: string, from: string): Promise<string | null>;
  /** Opens a file of this computer in the app the system has for it. */
  openFile?(path: string): void;
  /** Told of a newer app where it cannot install itself. */
  onNewer(show: (app: NewerApp) => void): void;
  /** Told of a link to open beside the chat: one that only the other machine reaches. */
  onSite(open: (url: string) => void): void;
}

declare global {
  interface Window {
    makkerDesktop?: Desktop;
  }
}

/** The app, or undefined in a browser. */
export const desktop = (): Desktop | undefined => window.makkerDesktop;

/** The site a web address is on, port and all: the same with `www.` and without. */
export const siteOf = (url = ""): string | undefined => URL.parse(url)?.host.replace(/^www\./, "");
