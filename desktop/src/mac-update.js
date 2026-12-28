// Putting a newer app in this one's place on a Mac. The system's own way to do that
// (Squirrel, which electron-updater hands the update to) takes only a signed app.

import { execFile } from "node:child_process";
import { dirname, join, resolve } from "node:path";
import { promisify } from "node:util";

import { app } from "electron";
// Electron's own `fs` takes the archive in an app for a folder.
import fs from "original-fs";

const BUNDLE = resolve(process.execPath, "../../..");

/** Unpack the app in `zip`, and say where. Fails where this one may not be replaced: its
 *  folder is not the user's to change, or macOS runs it from a copy because it was never
 *  moved out of the folder it was downloaded to. */
export async function unpack(zip) {
  const folder = join(app.getPath("userData"), "update");
  for (const path of [BUNDLE, dirname(BUNDLE)]) fs.accessSync(path, fs.constants.W_OK);
  fs.rmSync(folder, { recursive: true, force: true });
  await promisify(execFile)("/usr/bin/ditto", ["-xk", zip, folder]);
  return join(folder, "Makker.app");
}

/** Put the unpacked app in this one's place, which goes on running until it quits. */
export function putInPlace(unpacked) {
  const old = `${unpacked}.old`;
  fs.renameSync(BUNDLE, old);
  try {
    fs.renameSync(unpacked, BUNDLE);
  } catch (error) {
    fs.renameSync(old, BUNDLE);
    throw error;
  }
  fs.rmSync(old, { recursive: true, force: true });
}
