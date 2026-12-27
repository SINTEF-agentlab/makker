// The desktop app around this page, where it runs in one (desktop/ in the
// repository). It adds what a browser does not let a page do.

/** A newer app than this one, for the user to install. */
export interface NewerApp {
  version: string;
  /** Its installer. */
  url: string;
}

export interface Desktop {
  /** The system's folder dialog, which says what the folder is for: its path, or null
   *  when the dialog was closed. */
  pickFolder(ask: string, action: string, from: string): Promise<string | null>;
  /** Told of a newer app where it cannot install itself. */
  onNewer(show: (app: NewerApp) => void): void;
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
