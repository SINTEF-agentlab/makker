---
hide:
  - navigation
  - toc
---

<div class="mk-hero" markdown>

# An AI agent for computational science

<p class="mk-lead">Ask Makker a question. It plans the study, writes and runs
the simulations, reads the results and decides what to try next, on its own or
with you, and keeps a record of every step.</p>

[Get started](usage.md){ .md-button .md-button--primary }
[How it works](architecture.md){ .md-button }

</div>

## Install

=== "macOS and Linux"

    ```sh
    curl -LsSf https://sintef-agentlab.github.io/makker/install.sh | sh
    ```

=== "Windows"

    ```powershell
    powershell -ExecutionPolicy ByPass -c "irm https://sintef-agentlab.github.io/makker/install.ps1 | iex"
    ```

[The desktop app](desktop.md) has Makker in a window of its own. Its installers come
with the next release; until then you can build it.

Then start it:

```sh
makker
```

Makker opens in your browser and asks for a folder to work in; **New folder**
there makes one. Started in a folder, it works there. Ask for what you want to
find out, and the agent adds the plugins the task needs.
[Installation and usage](usage.md) has the rest: the terminal UI, models and
keys, and what the install changes.

## Examples

<figure class="mk-shot" markdown>
![Makker in the browser: a geothermal doublet simulated with Fimbul, the cold plume around the injector in JutulDarcy's 3D explorer beside the chat and its results](images/hero-dark.jpg#only-dark)
![Makker in the browser: a geothermal doublet simulated with Fimbul, the cold plume around the injector in JutulDarcy's 3D explorer beside the chat and its results](images/hero-light.jpg#only-light)
<figcaption>"Simulate 200 years of heat production from Fimbul's geothermal
doublet example. Show the temperature in JutulDarcy's 3D reservoir explorer,
opened at year 200 and seen from the side and a little above, with the warm
rock filtered away so the cold plume around the injector shows, and the wells
drawn only a little above the reservoir. Also plot the temperature of the
produced water over the 200 years." Two more messages said what the browser
showed: first one red shape, then red outlines around the plume.</figcaption>
</figure>

<div class="mk-gallery" markdown>

<figure markdown>
![The SPE11C CO2 storage benchmark run in JutulDarcy: the CO2 under the anticline at year 1,000 in JutulDarcy's reservoir viewer, beside the chat and its results](images/examples/spe11c-dark.jpg#only-dark)
![The SPE11C CO2 storage benchmark run in JutulDarcy: the CO2 under the anticline at year 1,000 in JutulDarcy's reservoir viewer, beside the chat and its results](images/examples/spe11c-light.jpg#only-light)
<figcaption>"Run the SPE11C CO2 storage benchmark with JutulDarcy's own setup
for it, on a grid of about 60,000 cells. Show the result in JutulDarcy's
interactive reservoir viewer, opened at year 1,000 on the CO2, looking at the
anticline from the side at an angle with the depth stretched and the wells
drawn only a little above the reservoir, and plot the CO2 inventory over the
1,000 years with JutulDarcy's own inventory plot." One more message asked for
the reservoir to fill more of the view, with the cells holding hardly any CO2
hidden.</figcaption>
</figure>

<figure markdown>
![The Norne field model run in OPM Flow, with the oil saturation and 36 wells in 3D](images/examples/norne-dark.jpg#only-dark)
![The Norne field model run in OPM Flow, with the oil saturation and 36 wells in 3D](images/examples/norne-light.jpg#only-light)
<figcaption>"Run the Norne field model in decks/NORNE/NORNE_ATW2013.DATA with OPM Flow.
Then show the oil saturation at the end of the history in an interactive 3D
view with the wells, looking down on the field at an angle with the depth
stretched five times, and plot the field oil and water production rates."</figcaption>
</figure>

<figure markdown>
![A battery cell studied in BattMo: the answer in the chat, beside what was tried and what came of it, from the causes tested against each other to the one design change that was kept](images/examples/battery-dark.jpg#only-dark)
![A battery cell studied in BattMo: the answer in the chat, beside what was tried and what came of it, from the causes tested against each other to the one design change that was kept](images/examples/battery-light.jpg#only-light)
<figcaption>"The Chen 2020 cell in BattMo gives much less of its capacity at 3C than at C/10.
What holds it back? Test the likely causes against each other, then find the one
design change that helps most at 3C and costs at most 5% of the energy at C/10.
Show me the discharge curves." Beside the chat is the study: what was tried and
what came of it, which Makker writes of any session.</figcaption>
</figure>

<figure markdown>
![A film of Gray-Scott patterns forming, made in Python](images/examples/patterns-dark.jpg#only-dark)
![A film of Gray-Scott patterns forming, made in Python](images/examples/patterns-light.jpg#only-light)
<figcaption>"Simulate the Gray-Scott reaction-diffusion model in Python on a 256x256 grid
with parameters that form spots and stripes, and show me a film of the pattern
forming." No plugin needed.</figcaption>
</figure>

</div>

## What it comes with

<p class="mk-logos">
  <a href="https://github.com/sintefmath/JutulDarcy.jl"><img src="images/logos/jutuldarcy.png#only-light" alt="JutulDarcy"><img src="images/logos/jutuldarcy-dark.png#only-dark" alt="JutulDarcy"></a>
  <a href="https://github.com/OPM/opm-simulators"><img src="images/logos/opm-light.png#only-light" alt="OPM Flow"><img src="images/logos/opm-dark.png#only-dark" alt="OPM Flow"></a>
  <a href="https://github.com/BattMoTeam/BattMo.jl"><img src="images/logos/battmo-light.png#only-light" alt="BattMo"><img src="images/logos/battmo-dark.png#only-dark" alt="BattMo"></a>
  <a href="https://github.com/sintefmath/Fimbul.jl"><img src="images/logos/fimbul-light.png#only-light" alt="Fimbul"><img src="images/logos/fimbul-dark.png#only-dark" alt="Fimbul"></a>
  <a href="https://github.com/sintefmath/Mocca.jl"><img src="images/logos/mocca-light.png#only-light" alt="Mocca"><img src="images/logos/mocca-dark.png#only-dark" alt="Mocca"></a>
</p>

What Makker knows about a field comes from its [plugins](plugins.md). A plugin
is a folder of guides with what they need: Julia packages, a program, MCP
servers. Makker comes with these:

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
[make a plugin](adding-a-simulator.md); plugins written for Claude Code and
other agents work as they are.

## Read on

<div class="mk-columns" markdown>

<div markdown>

### Use it

- [Installation and usage](usage.md)
- [Plugins](plugins.md)
- [Subagents](subagents.md)
- [Jobs](jobs.md)
- [Models](models.md)
- [Use from another agent](mcp.md)
- [Approval and safety](approval.md)

</div>

<div markdown>

### How it works

- [Overview](architecture.md)
- [The REPL kernels](julia-kernel.md)
- [Pictures and views](pictures.md)
- [Memory](memory.md)
- [The trace](trace.md)

</div>

<div markdown>

### Build on it

- [Making a plugin](adding-a-simulator.md)
- [Building your application](extending-for-your-application.md)
- [Improving the agent](improving-the-agent.md)
- [Evaluation](evaluation.md)
- [Development](development.md)

</div>

</div>
