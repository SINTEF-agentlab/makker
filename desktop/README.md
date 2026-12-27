# The desktop app

An Electron window on the web UI of the Makker installed on the computer.
[docs/desktop.md](../docs/desktop.md) says what it does.

- `src/main.js`: the windows, the menus, the links, the app's own updates.
- `src/makker.js`: finds, installs, starts and ends Makker. No Electron in it.
- `src/remote.js`: the same for a Makker on another machine, over `ssh`.
- `src/mac-update.js`: puts a newer app in this one's place on a Mac.
- `src/start.html`, `src/start-page.js`: the page shown while there is no Makker to
  show. `src/connect.html`, `src/connect-page.js`: the one that asks for a machine.
- `src/preload.cjs`: what a page can ask of the app.

With Node 22 or newer and a checkout set up as [development](../docs/development.md)
says:

```sh
npm ci
MAKKER_COMMAND=../.venv/bin/makker npm start
MAKKER_COMMAND=../.venv/bin/makker npm test
npm run dist
```

Ubuntu lets only programs it knows make the sandbox that websites open in, and the `.deb`
makes the app one of them. To run this code there, allow it to all:
`sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0`.

`npm run dist` writes the installers for this system to `dist/`. The app has no
settings of its own and knows little about Makker on purpose: what can be done in the
web UI is done there, where a browser gets it too.
