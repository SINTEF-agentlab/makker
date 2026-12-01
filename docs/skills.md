# Skills

A skill is a folder holding a `SKILL.md`: a frontmatter block with a `name` and
a `description`, then instructions. Makker lists every skill's name and
description to the agent, which reads the rest when a task matches. Skills use
the open [Agent Skills](https://agentskills.io/specification) format, so a skill
written for another agent works in Makker too.

```markdown
---
name: calibrate-permeability
description: History-match permeability multipliers against observed well rates. Use when the user wants a model to match production data.
---

# Calibrating permeability

1. ...
```

## Where Makker finds skills

From lowest to highest precedence; when two skills share a name, the later
folder's skill is used:

| Label | Folder | What goes there |
|---|---|---|
| Built-in | the package's `simulators/shared_skills/` | Skills that ship with Makker |
| *Simulator* | the package's `simulators/<sim>/skills/` | The active simulator's skills |
| *Extension* | a `Capability`'s `skill_dirs` | Skills an extension package adds |
| Agents | `~/.agents/skills` | Skills shared with other agents, e.g. from `npx skills add -g` |
| User | `skills/` in the state home (`~/.local/share/makker/skills`) | Your own skills, in every folder |
| Project | `.agents/skills` in the workspace | Skills for this folder, which can be committed with it |

A skill of your own with the same name as a bundled one replaces it, which is
how you change a bundled skill. `makker skills` marks every replacement, so an
update to the bundled skill doesn't go unnoticed.

Makker reads the folders again at every message. A skill added, changed or
removed while a session runs counts from the next message.

## Calling a skill up

The agent reads a skill when a task matches its description. To make sure it
uses one, start the message with the skill's name: `/calibrate-permeability fit
the rates in wells.csv` hands the agent that skill's instructions along with the
message. `/` in the web UI's and the terminal's message box lists your skills
under the commands; a command of the same name wins. `makker run
"/calibrate-permeability …"` works the same way.

A skill marked `disable-model-invocation: true` in its frontmatter is one only you
call up: the agent isn't offered it, and `/name` still works.

## Adding a skill

- **Ask Makker.** "Turn what we just did into a skill" writes one from the
  session (the built-in `creating-skills` skill tells the agent how). The write
  goes through approval like any other file outside the workspace.
- **The web UI.** **Skills** in the sidebar, then **Add**: pick where it goes
  (yours, or this folder's), then upload a `.zip` of a skill folder or a
  `SKILL.md`, write one, or ask Makker. A file dropped on the dialog is uploaded
  too.
- **`makker skills add <path>`** checks the skill and copies it into your User
  folder, or into the Project folder with `--project`. The path is a skill
  folder, a folder of skill folders, a `.zip` of either, or a lone `SKILL.md`.
- **By hand.** Copy a skill folder into one of the folders above. Installers
  that write `.agents/skills`, such as `npx skills add owner/repo` (or `-g` for
  `~/.agents/skills`), work with no extra step.

## Managing skills

The web UI's Skills dialog lists every skill with a switch to turn it off. A
click opens a skill, and your own can be deleted there. `/skills` in the terminal UI lists them. From the
command line:

```sh
makker skills                  # every skill, where it is, and its state
makker skills disable pdf      # turn a skill off, in every folder
makker skills enable pdf
makker skills remove my-skill  # delete one of your User or Project skills
```

Turning a skill off keeps its files and hides it from the agent. The names are
kept as `disabled_skills` in the user `config.toml`. Bundled and Agents skills
can only be turned off. `makker skills remove` only deletes skills in your User
and Project folders.

`makker skills` also says why a skill doesn't load: no frontmatter, YAML that
doesn't parse (quote a description that contains a colon), or no name or
description. Smaller faults, such as a name that doesn't match its folder, are
shown as notes, and the skill still loads.

## Trust

A skill is instructions the agent follows, and it can tell the agent to run
code. Add skills only from sources you trust. Project skills load from any
folder you start Makker in, as the folder's other files can steer the agent
too. Be careful with approval mode `auto` in a folder you don't know.

## Evals

Evals and the lab run with the bundled skills only (`user_skills=False` on the
session), so your own skills don't change what an eval measures.
