---
name: reservoir-decks
description: "Read, check and change an Eclipse-format reservoir deck (.DATA): its sections, its unit system and its include files."
---

# Eclipse-format decks

A deck, `CASE.DATA`, is a text file that JutulDarcy and OPM Flow both read.
Read it before running it: most surprises in a result are already in the deck.

## Layout

Sections come in a fixed order, each opened by its name on a line of its own:
`RUNSPEC` (size, phases, units, start date), `GRID` (geometry and rock),
`EDIT` (optional), `PROPS` (fluid tables), `REGIONS` (optional), `SOLUTION`
(the initial state), `SUMMARY` (which curves are written) and `SCHEDULE`
(wells, controls and time).

A keyword stands on a line of its own, and each of its records ends with `/`;
a keyword with several records ends with a `/` of its own. `--` starts a
comment, `3*0.2` is the value three times, and `1*` leaves an item at its
default. `INCLUDE` reads another file in place, its path counted from the
deck's folder.

## Units

One word in `RUNSPEC`, `FIELD`, `METRIC` or `LAB`, sets the units of every
number in the deck and in Flow's result files; without one it is `METRIC`.
JutulDarcy converts a deck to SI when it reads it, so one case has different
numbers in the two simulators until one side is converted. A unit left
unconverted shows as a result off by a large factor: permeability in mD read
as m², time in days read as seconds.

## Before a run

- Read `RUNSPEC` for the phases and units, and `DIMENS` for the number of
  cells.
- Check that every `INCLUDE` file is there.
- Read `SCHEDULE` to the end: the wells, what controls each, and how long the
  run is.

## A variant of a deck

Write the variant beside the original, so the includes still resolve
(`CASE_KX2.DATA` next to `CASE.DATA`), change one thing, and say in a comment
at the top what changed. Do not edit an include file that other decks read:
copy it under a new name and point the variant at the copy. For many variants
in JutulDarcy, read the deck once and change the model in Julia (the
`ensembles` skill).
