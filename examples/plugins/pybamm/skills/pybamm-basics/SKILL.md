---
name: pybamm-basics
description: Set up and solve a lithium-ion cell model in PyBaMM, run an experiment, and read variables from the solution.
---

# PyBaMM basics

```python
import pybamm

model = pybamm.lithium_ion.SPM()  # or SPMe(), DFN()
params = pybamm.ParameterValues("Chen2020")  # a named parameter set
experiment = pybamm.Experiment(["Discharge at 1C until 2.5 V"])
sim = pybamm.Simulation(model, parameter_values=params, experiment=experiment)
sol = sim.solve()

t = sol["Time [s]"].entries
v = sol["Voltage [V]"].entries
q = sol["Discharge capacity [A.h]"].entries
```

- Without an experiment, give the time span in seconds: `sim.solve([0, 3600])`.
  The run stops early when the model's own limits are reached;
  `sol.termination` says why (`event: Minimum voltage [V]`).
- Variables are looked up by name with the unit in brackets.
  `model.variable_names()` lists them; filter the list, it is long.
- Parameters are a dictionary keyed the same way:
  `params["Nominal cell capacity [A.h]"]`. Change one with
  `params.update({...})` before building the simulation.
- An experiment is a list of plain-language steps: `"Charge at C/2 until 4.2 V"`,
  `"Hold at 4.2 V until C/50"`, `"Rest for 1 hour"`.
- SPM is fast and has no electrolyte dynamics, DFN is the full model. Check a
  conclusion drawn with SPM against DFN when it depends on high rates.

Plot with matplotlib and save the figure to a file.
