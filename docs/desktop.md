# The desktop app

Makker as an app of its own: a window with the [web UI](web-ui.md) in it, which
starts Makker when you open it and ends it when you quit. It is the same Makker as
in a terminal, with the same projects, chats, keys and settings, so you can use
both.

## Installation

Download it, open it, and it does the rest:

| System | Installer |
|---|---|
| macOS, Apple silicon | [Makker-mac-arm64.dmg](https://github.com/SINTEF-agentlab/makker/releases/latest/download/Makker-mac-arm64.dmg) |
| macOS, Intel | [Makker-mac-x64.dmg](https://github.com/SINTEF-agentlab/makker/releases/latest/download/Makker-mac-x64.dmg) |
| Windows | [Makker-win-x64.exe](https://github.com/SINTEF-agentlab/makker/releases/latest/download/Makker-win-x64.exe) |
| Ubuntu and Debian | [Makker-linux-amd64.deb](https://github.com/SINTEF-agentlab/makker/releases/latest/download/Makker-linux-amd64.deb) |
| Other Linux | [Makker-linux-x86_64.AppImage](https://github.com/SINTEF-agentlab/makker/releases/latest/download/Makker-linux-x86_64.AppImage) |

On a computer without Makker the app offers to set it up. That runs the same
[install script](usage.md#installation) as the line for a terminal, so the `makker`
command is there afterwards too. It takes a minute or two and about 1 GB. Makker then
opens, asks for the key of a model provider, and compiles Julia's base packages while
you start (a few minutes, once; a first Julia call waits for them). Nothing needs
administrator rights except the `.deb`.

The installers are not signed yet, so the system asks before it opens the app for
the first time. On macOS, open it once, then choose **Open Anyway** in System
Settings under Privacy & Security and give your password. On Windows, choose
**More info** and **Run anyway**.

## What it adds to the browser

- **Open folder** is the system's own dialog.
- On a Mac, closing the window leaves Makker working; click the app's icon to have
  the window back. On Windows and Linux the app quits with its window.
- Quitting while an agent or a job works asks first, and the computer does not go
  to sleep meanwhile.
- A figure popped out of the canvas is a window of its own. Links open in your
  browser.

## Which Makker it runs

The app runs the `makker` a terminal would, with the environment your login shell
sets up: the same PATH, so the same Julia and simulators, and the same API keys.
Set `MAKKER_COMMAND` to the path of another one, such as a checkout's
`.venv/bin/makker`. When it is older than the app needs, the app takes a newer one
where there is one, and otherwise offers to update it.

It listens on this computer only, on port 8743 when that is free, and answers no
one but the app. It ends with the app, also when the app crashes.
**Help > Show Log** opens what it said since the app started.

## Updates

Makker updates from the foot of the sidebar, as in the browser. The app around it
changes rarely and updates itself: it looks for a release once a day, fetches it in
the background and installs it when you quit. **Check for updates** in Makker's
Settings turns both off. The `.deb` and, until they are signed, the Mac apps cannot
update themselves: there the foot of the sidebar offers the download, to install over
the old one.

## Uninstalling

Remove the app as any other. Makker itself, with your chats and settings, stays:
`uv tool uninstall makker` removes the program, and
[configuration](configuration.md) says where the data is.
