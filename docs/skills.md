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
| Built-in | the package's `skills/` | Skills that ship with Makker |
| *Plugin* | a [plugin](plugins.md)'s `skills/`, or a `Plugin`'s `skill_dirs` | The skills of the session's plugins |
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
- **The web UI.** **Skills** in the sidebar (or `/skills`), then
  **Add**: write one, upload a `.zip` of a skill folder or a `SKILL.md`, or ask
  Makker, and pick where it goes (yours, or this folder's). A file dropped on
  the dialog is uploaded too.
- **`makker skills add <path>`** checks the skill and copies it into your User
  folder, or into the Project folder with `--project`. The path is a skill
  folder, a folder of skill folders, a `.zip` of either, or a lone `SKILL.md`.
- **By hand.** Copy a skill folder into one of the folders above. Installers
  that write `.agents/skills`, such as `npx skills add owner/repo` (or `-g` for
  `~/.agents/skills`), work with no extra step.

## Managing skills

The web UI's Skills dialog lists every skill with a switch to turn it off. A
click shows where a skill is, **Open** the skill, and your own can be deleted there. `/skills` in the terminal UI lists them. From the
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

## Testing a skill

A skill can fail in two ways a test can catch: it doesn't load when it should
(or loads when it shouldn't), or it loads and doesn't help. Tests for both live
in the skill's `evals/` folder, in the files the Agent Skills guides describe
([descriptions](https://agentskills.io/skill-creation/optimizing-descriptions),
[output quality](https://agentskills.io/skill-creation/evaluating-skills)), so
they travel with the skill and other agents can run them too.

```text
calibrate-permeability/
├── SKILL.md
└── evals/
    ├── eval_queries.json   # does it load?
    ├── evals.json          # does it help?
    └── files/              # input files for the cases
```

**Trigger queries** are prompts, and whether the skill should load for each:

```json
[
  {"query": "Fit the region multipliers so the water cuts match wells.csv", "should_trigger": true},
  {"query": "Plot the pressure in the top layer", "should_trigger": false}
]
```

The skill has loaded when the agent reads its `SKILL.md`, or the prompt calls
it up with `/name`. Each query runs three times (`--runs`). One that should load
the skill passes when it loads in more than half of the runs, one that should
not when it loads in fewer than half. A run stops as soon as the agent reads
the skill, or after four model calls without it. The most useful queries that
should not load it are near misses: they share the skill's words but need
something else.

**Cases** are tasks that run with the skill and without it:

```json
{
  "skill_name": "calibrate-permeability",
  "evals": [
    {
      "id": 1,
      "prompt": "Fit the permeability multiplier in region 2 to the rates in wells.csv.",
      "expected_output": "A fitted multiplier and a plot of simulated against observed rates.",
      "files": ["evals/files/wells.csv"],
      "assertions": [
        "The reply gives one multiplier for region 2",
        "A plot compares the simulated and observed rates"
      ]
    }
  ]
}
```

A model judges each assertion from the session and the files the agent left,
and gives its evidence: the model under test, unless `--grader` names another.
A case with no assertions is judged against its `expected_output`. The `files`
are copied into the workspace under their path in `evals/files/`, and the
prompt lists them.

A case can also hold a `makker` object, which other agents ignore: `plugins`
(the plugins its folder lists, in place of those the skill is tested on),
`needs_env` (the project's Julia environment, for a case that runs one), `needs_display`,
`time_limit` in seconds, `answer` and `expect` (values the agent ends its reply
with, checked within a tolerance), and `checks` (bench scorers by name):

```json
"makker": {
  "plugins": ["jutuldarcy"],
  "needs_env": true,
  "expect": {"multiplier": [1.8, 0.1]},
  "checks": [{"used_tools": ["run_julia"]}, "typed_numbers_shown"]
}
```

Run them with `makker skills test`:

```sh
makker skills test calibrate-permeability                  # queries, then cases with and without it
makker skills test calibrate-permeability --triggers-only  # only whether it loads
makker skills test ./path/to/skill --model openrouter:qwen/qwen3.8-27b
```

For a skill that writes a summary file in a team's format, on gpt-6-luna:

```text
Trigger queries (2 runs each)
  loaded  should  result  query
  2/2     yes     pass    Give me the usual summary of measurements.csv.
  2/2     yes     pass    can you do the column stats for the pressure log in measurements.csv
  0/2     no      pass    Plot pressure against t from measurements.csv.
  0/2     no      pass    Fit a straight line to rate against t in measurements.csv and report …
Loads for 2 of 2 queries that should load it, and for 0 of 2 that should not.

Cases
                               with skill    without
usual-summary  passed          1/1           0/1
               assertions      4/4           0/4
               tool calls      5             3
               API probes      0             0
               tokens          59k           38k
               time            30s           19s
               read the skill  1/1           0/1
```

Every run is a real session on the model, so it costs what a session costs. It
runs with the settings of a new user, the bundled skills and the skill under
test, so your other skills and settings don't change the result. A plugin's
skill runs with that plugin; any other with the plugins the folder lists, or
with JutulDarcy, the benchmark's, where it lists none. A bundled
skill is tested against a run with it turned off, and the bench samples that
exercise it run too. The command exits with 1 when a query or a case fails, and
ends with the command that opens its logs in Inspect's viewer: every session,
and the grader's evidence for each assertion.
`creating-skills` writes trigger queries for each skill it writes.

## Evals

Evals and the lab run with the bundled skills only (`user_skills=False` on the
session), so your own skills don't change what an eval measures. To measure
one, add it to a run (see [skills in an eval](evaluation.md#skills-with-and-without)).
