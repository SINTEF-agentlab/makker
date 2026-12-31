<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/makker-dark.svg">
    <img src="https://sintef-agentlab.github.io/makker/images/makker-light.svg" alt="Makker" width="250">
  </picture>
</p>

<h3 align="center">An AI agent for computational science</h3>

<p align="center">
  Ask Makker a question. It plans the study, writes and runs the simulations,<br>
  reads the results and decides what to try next, and keeps a record of every step.
</p>

<p align="center">
  <a href="https://pypi.org/project/makker/"><img src="https://img.shields.io/pypi/v/makker.svg" alt="PyPI"></a>
  <a href="https://github.com/SINTEF-agentlab/makker/actions/workflows/ci.yml"><img src="https://github.com/SINTEF-agentlab/makker/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://sintef-agentlab.github.io/makker/"><img src="https://img.shields.io/badge/docs-website-003c65" alt="Documentation"></a>
  <a href="https://github.com/SINTEF-agentlab/makker/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-green.svg" alt="MIT license"></a>
</p>

<p align="center">
  <a href="#install">Install</a> ·
  <a href="#examples">Examples</a> ·
  <a href="#what-it-comes-with">What it comes with</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="https://sintef-agentlab.github.io/makker/">Documentation</a>
</p>

*Makker* (MAHK-er) is Norwegian for the partner you do a job with. It works in
a folder of yours, with live Julia and Python sessions, the shell and the
programs on your machine, and it can carry a study on its own or work through
it with you.

## Install

On macOS and Linux:

```sh
curl -LsSf https://sintef-agentlab.github.io/makker/install.sh | sh
```

On Windows, in PowerShell:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://sintef-agentlab.github.io/makker/install.ps1 | iex"
```

The script installs [uv](https://docs.astral.sh/uv/) where there is none,
installs Makker with it, and runs `makker setup`, which fetches Julia if the
machine has none, compiles the Julia packages once (a few minutes) and asks
for the key of a model provider. Nothing needs administrator rights.

[The desktop app](https://sintef-agentlab.github.io/makker/desktop/) has Makker in a
window of its own. Its installers come with the next release; until then you can build it.

## Start

```sh
makker
```

Makker opens in your browser and asks for a folder to work in; **New folder**
there makes one. Started in a folder, it works there. Ask for what you want to
find out: the agent adds the plugins the task needs, or you choose them first
with `makker plugins add jutuldarcy`. `makker tui` works in the terminal
instead, and `makker run "<prompt>"` runs one turn from a script, both in the
folder they are started in.

It works with OpenAI, Anthropic, Google, OpenRouter, local models through
[Ollama](https://ollama.com) and your own model server, and you can switch
model in the middle of a session.

## Examples

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/hero-dark.jpg">
    <img src="https://sintef-agentlab.github.io/makker/images/hero-light.jpg" alt="Makker in the browser: a geothermal doublet simulated with Fimbul, the cold plume around the injector in JutulDarcy's 3D explorer beside the chat and its results" width="85%">
  </picture>
</p>
<p align="center"><sub><i>"Simulate 200 years of heat production from Fimbul's geothermal doublet example. Show the temperature in JutulDarcy's 3D reservoir explorer, opened at year 200 and seen from the side and a little above, with the warm rock filtered away so the cold plume around the injector shows, and the wells drawn only a little above the reservoir. Also plot the temperature of the produced water over the 200 years."</i> Two more messages said what the browser showed: first one red shape, then red outlines around the plume.</sub></p>

<table>
  <tr>
    <td width="50%"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/images/examples/spe11c-dark.jpg"><img src="https://sintef-agentlab.github.io/makker/images/examples/spe11c-light.jpg" alt="The SPE11C CO2 storage benchmark run in JutulDarcy: the CO2 under the anticline at year 1,000 in JutulDarcy's reservoir viewer, beside the chat and its results"></picture></td>
    <td width="50%"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/images/examples/norne-dark.jpg"><img src="https://sintef-agentlab.github.io/makker/images/examples/norne-light.jpg" alt="The Norne field model run in OPM Flow, with the oil saturation and 36 wells in 3D"></picture></td>
  </tr>
  <tr>
    <td><sub><i>"Run the SPE11C CO2 storage benchmark with JutulDarcy's own setup for it, on a grid of about 60,000 cells. Show the result in JutulDarcy's interactive reservoir viewer, opened at year 1,000 on the CO2, looking at the anticline from the side at an angle with the depth stretched and the wells drawn only a little above the reservoir, and plot the CO2 inventory over the 1,000 years with JutulDarcy's own inventory plot."</i> One more message asked for the reservoir to fill more of the view, with the cells holding hardly any CO2 hidden.</sub></td>
    <td><sub><i>"Run the Norne field model in decks/NORNE/NORNE_ATW2013.DATA with OPM Flow. Then show the oil saturation at the end of the history in an interactive 3D view with the wells, looking down on the field at an angle with the depth stretched five times, and plot the field oil and water production rates."</i></sub></td>
  </tr>
  <tr>
    <td width="50%"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/images/examples/battery-dark.jpg"><img src="https://sintef-agentlab.github.io/makker/images/examples/battery-light.jpg" alt="A battery cell studied in BattMo: the answer in the chat, beside what was tried and what came of it, from the causes tested against each other to the one design change that was kept"></picture></td>
    <td width="50%"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/images/examples/patterns-dark.jpg"><img src="https://sintef-agentlab.github.io/makker/images/examples/patterns-light.jpg" alt="A film of Gray-Scott patterns forming, made in Python"></picture></td>
  </tr>
  <tr>
    <td><sub><i>"The Chen 2020 cell in BattMo gives much less of its capacity at 3C than at C/10. What holds it back? Test the likely causes against each other, then find the one design change that helps most at 3C and costs at most 5% of the energy at C/10. Show me the discharge curves."</i> Beside the chat is the study: what was tried and what came of it, which Makker writes of any session.</sub></td>
    <td><sub><i>"Simulate the Gray-Scott reaction-diffusion model in Python on a 256x256 grid with parameters that form spots and stripes, and show me a film of the pattern forming."</i> No plugin needed.</sub></td>
  </tr>
</table>

## What it comes with

<p align="center">
  <a href="https://github.com/sintefmath/JutulDarcy.jl"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/images/logos/jutuldarcy-dark.png"><img src="https://sintef-agentlab.github.io/makker/images/logos/jutuldarcy.png" alt="JutulDarcy" width="168"></picture></a>
  <a href="https://github.com/OPM/opm-simulators"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/images/logos/opm-dark.png"><img src="https://sintef-agentlab.github.io/makker/images/logos/opm-light.png" alt="OPM Flow" width="168"></picture></a>
  <a href="https://github.com/BattMoTeam/BattMo.jl"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/images/logos/battmo-dark.png"><img src="https://sintef-agentlab.github.io/makker/images/logos/battmo-light.png" alt="BattMo" width="168"></picture></a>
  <a href="https://github.com/sintefmath/Fimbul.jl"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/images/logos/fimbul-dark.png"><img src="https://sintef-agentlab.github.io/makker/images/logos/fimbul-light.png" alt="Fimbul" width="168"></picture></a>
  <a href="https://github.com/sintefmath/Mocca.jl"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/images/logos/mocca-dark.png"><img src="https://sintef-agentlab.github.io/makker/images/logos/mocca-light.png" alt="Mocca" width="168"></picture></a>
</p>

What Makker knows about a field comes from its plugins. A plugin is a folder of
guides with what they need: Julia packages, a program, MCP servers. Makker
comes with these:

| Plugin | For |
|---|---|
| `jutuldarcy` | Flow in porous media, from reservoirs to CO2 storage, with [JutulDarcy.jl](https://github.com/sintefmath/JutulDarcy.jl) |
| `opm` | The [OPM Flow](https://github.com/OPM/opm-simulators) reservoir simulator on your machine, with Eclipse-format decks |
| `reservoir` | JutulDarcy and OPM Flow together: one deck, or one case in both |
| `ert` | History matching with Equinor's [ERT](https://github.com/equinor/ert): an ensemble of OPM Flow runs, updated with ES-MDA |
| `battmo` | Battery cells: cycling, voltage and concentration, with [BattMo.jl](https://github.com/BattMoTeam/BattMo.jl) |
| `fimbul` | Geothermal doublets, heat storage and borehole heat exchangers, with [Fimbul.jl](https://github.com/sintefmath/Fimbul.jl) |
| `mocca` | CO2 capture by adsorption: breakthrough columns and swing cycles, with [Mocca.jl](https://github.com/sintefmath/Mocca.jl) |

None of them is needed: without a plugin the agent works in Julia, Python and
the shell like in any other folder. To teach it your own code or program,
[make a plugin](https://sintef-agentlab.github.io/makker/adding-a-simulator/);
plugins written for Claude Code and other agents work as they are.

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/architecture-dark.svg">
  <img src="https://sintef-agentlab.github.io/makker/assets/architecture-light.svg" alt="Makker's parts: the interfaces, the session, its tools and what they reach, plugins, and what is kept on disk">
</picture>

Each session keeps a Julia and a Python REPL alive across turns, so data,
loaded packages and compiled code stay where the agent left them. It reads the
source of the packages installed in the project rather than relying on what
the model remembers. Long runs go to jobs that outlive a turn. Every message,
tool call and figure is written to a trace, from which Makker makes
transcripts and [studies](https://sintef-agentlab.github.io/makker/studies/), and against which its benchmark grades a run.
[How it works](https://sintef-agentlab.github.io/makker/architecture/) has the
details.

## Use it from another agent

`makker mcp serve` gives Makker's sessions to an agent you already use, which
brings its own model. Makker's repository is a plugin catalogue for Claude
Code, Codex and GitHub Copilot CLI:

```sh
claude plugin marketplace add SINTEF-agentlab/makker
claude plugin install makker@makker
```

[Use Makker from another agent](https://sintef-agentlab.github.io/makker/mcp/)
has the lines for the others.

## Development

```sh
git clone https://github.com/SINTEF-agentlab/makker
cd makker
uv sync
uv run pre-commit install
uv run pytest -m "not integration"    # the tests that need no Julia
(cd src/makker/interfaces/server/webapp && npm ci && npm run build)   # the web UI: Node.js 22.12+
uv run makker                         # Makker from the checkout
```

[Development](https://sintef-agentlab.github.io/makker/development/) covers the
test tiers, the web UI build and CI.

Makker is developed at [SINTEF](https://www.sintef.no/en/) and released under
the [MIT license](https://github.com/SINTEF-agentlab/makker/blob/main/LICENSE).
