---
name: creating-skills
description: Write a new skill, a reusable SKILL.md recipe, when the user asks to save a workflow, method, setup, or convention for later sessions, or to change one of their skills
---

# Creating a skill

A skill is a folder holding a `SKILL.md`: a short frontmatter block that says
what it is for, then the instructions. Every later session lists its name and
description, and reads the rest when a task matches. A good skill turns
something that worked here into a recipe the next session can follow without
rediscovering it.

## Where it goes

The skills section of your instructions names each skills folder with a label.

- **User**: the user's own skills, used in every folder. The default.
- **Project**: `.agents/skills` in the workspace, for skills that belong to this
  folder's work. It can be committed and shared with the folder. Use it when
  the user asks for a skill for this project or their team.
- Leave the other folders alone: they come with Makker, its simulator, or other
  tools. To change a bundled skill, write one with the same name in the User
  folder. It replaces the bundled one for this user.

Write the file with `write_file` at `<folder>/<name>/SKILL.md`. The folder is
created with it.

## Format

```markdown
---
name: calibrate-permeability
description: History-match permeability multipliers against observed well rates. Use when the user wants a model to match production data.
---

# Calibrating permeability

...
```

- `name`: lowercase letters, digits and single hyphens, at most 64 characters,
  and the same as the folder name.
- `description`: one or two sentences, under 1024 characters, saying what the
  skill does and when to use it, in words the user would use. It is all a
  later session sees when deciding whether to read the skill, so make it
  specific.
- Quote the description if it contains a colon.

## The body

- Write the method, not the history: the steps that worked, in order, the
  checks that show a step worked, and the mistakes to avoid. Leave out the
  dead ends unless they are a trap the next session would fall into too.
- Use calls you ran or checked in this session. Copy exact function names and
  arguments from the working code. Don't write them from memory.
- Make it reusable: name the inputs a new case changes (a file, a parameter
  range) instead of hard-coding this session's values, and give no paths into
  this session's output folder.
- Keep it under about 500 lines. Put long reference material in sibling files
  (`reference.md`) and scripts in `scripts/`, and say in the body when to read or
  run each one, by its path relative to the skill folder.
- Never put API keys, passwords or other secrets in a skill.

## Tests

Give the skill trigger tests in its folder, `evals/eval_queries.json`: prompts,
and whether the skill should load for each.

```json
[
  {"query": "Fit the region multipliers so the water cuts match wells.csv", "should_trigger": true},
  {"query": "Plot the pressure in the top layer", "should_trigger": false}
]
```

Write about five of each, as the user would type them. The ones that should load
the skill ask for what it does without naming it. The ones that should not are
near misses: they share its words but need something else.

When the user wants to know whether the skill helps, add cases in
`evals/evals.json`: `{"skill_name": "<name>", "evals": [{"id": 1, "prompt": ...,
"expected_output": ..., "assertions": [...]}]}`, each assertion a statement about
the result that can be checked. Input files go in `evals/files/` and are listed
in the case's `"files"`.

## Afterwards

The skill is in use from the user's next message. Tell the user its name and
where it is, and show the description so they can say whether it would come up
when they need it. `makker skills test <name>` runs its tests: how often it
loads for the queries, and the cases with the skill and without it.
