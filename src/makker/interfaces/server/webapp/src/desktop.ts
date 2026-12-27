// The desktop app around this page, where it runs in one (desktop/ in the
// repository). It adds what a browser does not let a page do.

export interface Desktop {
  /** The system's folder dialog, which says what the folder is for: its path, or null
   *  when the dialog was closed. */
  pickFolder(ask: string, action: string, from: string): Promise<string | null>;
}

declare global {
  interface Window {
    makkerDesktop?: Desktop;
  }
}

/** The app, or undefined in a browser. */
export const desktop = (): Desktop | undefined => window.makkerDesktop;
