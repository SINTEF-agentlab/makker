# Using your programs

With **Computer use** on, the agent sees and uses the programs open on your computer:
it reads a window, clicks, types, chooses from menus and drags in a 3D view. It is for
what a program does only in its window, and for showing you something there. Where a
program can be scripted, the agent scripts it.

It is off until you turn it on in **Settings** of the desktop app or the web UI, for all
projects and at once in the chats that are open (or with `computer_use = true` in the
[user config](configuration.md#user-config)). Then name the program: "ParaView is open: add a sphere with radius 2 and tell me how
many cells it has." The agent uses the same pointer and keyboard as you, so leave
them alone while it works. **Stop** ends it.

The first step in a chat asks for your approval, and "always allow" on the card
covers the rest of the chat ([approval](approval.md)). The agent can use every
program you have open, with all that you are signed in to there: close what it should
not touch. The pictures it takes of a window go to the model you chose.

## What it needs

The windows are read and used by [Cua Driver](https://github.com/trycua/cua), an open
source program that `uv` downloads (about 45 MB) the first time. Makker runs it with
its usage reports turned off. On a slow connection the first start can take longer than
a chat waits: run `uvx cua-driver==0.79.3 --version` once in a terminal then.

- **macOS** asks for two permissions, in the name of what you started Makker with:
  the desktop app, or your terminal. Turn it on in System Settings > Privacy &
  Security, under both **Accessibility** and **Screen & System Audio Recording**,
  then quit it and open it again.
- **Windows** needs no setup. A program that runs as administrator cannot be used.
- **Linux** needs an X11 session. A Wayland desktop lets few programs be used from
  outside.

Makker has to run on the computer you sit at: it sees the programs of the computer it
runs on. On a server without a desktop the setting is not there.
