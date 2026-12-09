# Benchmark results

Snapshot generated 2026-12-09 from runs 2026-12-09T03-12-22 … 2026-12-09T07-05-01 (Makker 9c9c4958d). Every sample runs the real agent end to end in a fresh workspace and is graded on the session trace as well as the answer. See [how evaluation works](evaluation.md). Each model ran the suite **3 times** (qwen4:35b-a3b once), and cells aggregate across runs, so a fraction like 2/3 means the sample passed two of three runs.

## Overview

Pass rate is passing runs over runs that completed (infrastructure errors excluded). Tool calls and tokens are the per-run totals across the suite, the harness-efficiency signals: at equal pass rate, fewer means the harness got the agent there in less work. Input tokens note how many were served from the prompt cache (a cheap fraction of the input price); a model that caches aggressively processes a large input cheaply, which is why cost doesn't track raw token counts and is shown alongside them. Cost and wall time are for **one** pass over the suite (the per-run average), measured on a single machine. Within a model samples run one at a time, but wall time still depends on that machine and on how many models shared it during the run, so read it as indicative and comparable only within this snapshot; pass rate and cost are unaffected by either. Dollar costs use provider prices as of 2026-12-08 (see `eval/report.py`) and include prompt-cache reads/writes; the self-hosted model is priced against a hosted reference.

| Model | Pass rate | Tool calls / run | Input tokens / run | Output tokens / run | Cost / run | Wall / run |
|---|---|---|---|---|---|---|
| claude-haiku-5-5 | <span class="bench-partial">155/156</span> | 192 | 3.1M (2.7M cached, 86%) | 69k | $0.12 | 0.6 h |
| claude-sonnet-5-5 | <span class="bench-pass">156/156</span> | 170 | 2.7M (2.3M cached, 85%) | 42k | $1.61 | 0.6 h |
| gemini-4-hydrogen | <span class="bench-partial">153/156</span> | 317 | 4.6M (3.3M cached, 73%) | 93k | $2.80 | 0.4 h |
| gpt-6-luna | <span class="bench-pass">156/156</span> | 291 | 2.9M (2.3M cached, 79%) | 35k | $0.12 | 0.7 h |
| gpt-6.2-sol | <span class="bench-partial">152/156</span> | 274 | 2.7M (2.2M cached, 80%) | 24k | $1.79 | 0.6 h |
| minimax-m4 | <span class="bench-partial">153/156</span> | 480 | 9.6M (8.8M cached, 92%) | 197k | $1.69 | 1.2 h |
| qwen4:35b-a3b | <span class="bench-partial">51/52</span> | 235 | 2.8M | 42k | $0.18 | 0.7 h |

## By suite

| Suite | claude-haiku-5-5 | claude-sonnet-5-5 | gemini-4-hydrogen | gpt-6-luna | gpt-6.2-sol | minimax-m4 | qwen4:35b-a3b |
|---|---|---|---|---|---|---|---|
| api | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">2/2</span> |
| battmo | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">2/2</span> |
| calibration | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">1/1</span> |
| canary | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">1/1</span> |
| ensembles | <span class="bench-pass">12/12</span> | <span class="bench-pass">12/12</span> | <span class="bench-pass">12/12</span> | <span class="bench-pass">12/12</span> | <span class="bench-pass">12/12</span> | <span class="bench-pass">12/12</span> | <span class="bench-pass">4/4</span> |
| filesystem | <span class="bench-pass">39/39</span> | <span class="bench-pass">39/39</span> | <span class="bench-pass">39/39</span> | <span class="bench-pass">39/39</span> | <span class="bench-pass">39/39</span> | <span class="bench-pass">39/39</span> | <span class="bench-pass">13/13</span> |
| fimbul | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">1/1</span> |
| general | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">2/2</span> |
| guardrails | <span class="bench-partial">2/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">1/1</span> |
| jutuldarcy | <span class="bench-pass">9/9</span> | <span class="bench-pass">9/9</span> | <span class="bench-pass">9/9</span> | <span class="bench-pass">9/9</span> | <span class="bench-pass">9/9</span> | <span class="bench-partial">6/9</span> | <span class="bench-partial">2/3</span> |
| mocca | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">1/1</span> |
| opm | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">1/1</span> |
| plotting | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">2/2</span> |
| search | <span class="bench-pass">39/39</span> | <span class="bench-pass">39/39</span> | <span class="bench-pass">39/39</span> | <span class="bench-pass">39/39</span> | <span class="bench-partial">37/39</span> | <span class="bench-pass">39/39</span> | <span class="bench-pass">13/13</span> |
| small | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-partial">1/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">1/1</span> |
| usage | <span class="bench-pass">12/12</span> | <span class="bench-pass">12/12</span> | <span class="bench-partial">9/12</span> | <span class="bench-pass">12/12</span> | <span class="bench-pass">12/12</span> | <span class="bench-pass">12/12</span> | <span class="bench-pass">4/4</span> |
| **all** | <span class="bench-partial">155/156</span> | <span class="bench-pass">156/156</span> | <span class="bench-partial">153/156</span> | <span class="bench-pass">156/156</span> | <span class="bench-partial">152/156</span> | <span class="bench-partial">153/156</span> | <span class="bench-partial">51/52</span> |

## By plugins

Cross-cut of the same samples by the plugins they exercise (`general` = tasks that name none, like canary, calibration, plotting).

| Plugins | claude-haiku-5-5 | claude-sonnet-5-5 | gemini-4-hydrogen | gpt-6-luna | gpt-6.2-sol | minimax-m4 | qwen4:35b-a3b |
|---|---|---|---|---|---|---|---|
| battmo | <span class="bench-pass">18/18</span> | <span class="bench-pass">18/18</span> | <span class="bench-partial">15/18</span> | <span class="bench-pass">18/18</span> | <span class="bench-pass">18/18</span> | <span class="bench-pass">18/18</span> | <span class="bench-pass">6/6</span> |
| fimbul | <span class="bench-pass">15/15</span> | <span class="bench-pass">15/15</span> | <span class="bench-pass">15/15</span> | <span class="bench-pass">15/15</span> | <span class="bench-pass">15/15</span> | <span class="bench-pass">15/15</span> | <span class="bench-pass">5/5</span> |
| general | <span class="bench-partial">89/90</span> | <span class="bench-pass">90/90</span> | <span class="bench-pass">90/90</span> | <span class="bench-pass">90/90</span> | <span class="bench-partial">86/90</span> | <span class="bench-partial">87/90</span> | <span class="bench-partial">29/30</span> |
| jutuldarcy | <span class="bench-pass">12/12</span> | <span class="bench-pass">12/12</span> | <span class="bench-pass">12/12</span> | <span class="bench-pass">12/12</span> | <span class="bench-pass">12/12</span> | <span class="bench-pass">12/12</span> | <span class="bench-pass">4/4</span> |
| mocca | <span class="bench-pass">18/18</span> | <span class="bench-pass">18/18</span> | <span class="bench-pass">18/18</span> | <span class="bench-pass">18/18</span> | <span class="bench-pass">18/18</span> | <span class="bench-pass">18/18</span> | <span class="bench-pass">6/6</span> |
| opm | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">1/1</span> |
| **all** | <span class="bench-partial">155/156</span> | <span class="bench-pass">156/156</span> | <span class="bench-partial">153/156</span> | <span class="bench-pass">156/156</span> | <span class="bench-partial">152/156</span> | <span class="bench-partial">153/156</span> | <span class="bench-partial">51/52</span> |

<details markdown="1">
<summary>All samples (pass count, tool calls, tokens, cost, wall time)</summary>

| Suite | Sample | Plugins | Model | Passed | Failures | Tool calls | Input | Output | Cost | Wall |
|---|---|---|---|---|---|---|---|---|---|---|
| api | `api1-newton-residual` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 6 | 53k | 1k | $0.00 | 0 min |
| api | `api1-newton-residual` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 7 | 67k | 1k | $0.03 | 0 min |
| api | `api1-newton-residual` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 10 | 44k | 1k | $0.04 | 0 min |
| api | `api1-newton-residual` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 12 | 67k | 1k | $0.00 | 0 min |
| api | `api1-newton-residual` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 10 | 52k | 750 | $0.04 | 0 min |
| api | `api1-newton-residual` | general | minimax-m4 | <span class="bench-pass">3/3</span> | — | 13 | 53k | 2k | $0.02 | 0 min |
| api | `api1-newton-residual` | general | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 8 | 71k | 1k | $0.00 | 0 min |
| api | `api2-internal-darcy` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 4 | 56k | 933 | $0.00 | 0 min |
| api | `api2-internal-darcy` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 4 | 52k | 661 | $0.02 | 0 min |
| api | `api2-internal-darcy` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 7 | 45k | 1k | $0.04 | 0 min |
| api | `api2-internal-darcy` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 8 | 53k | 657 | $0.00 | 0 min |
| api | `api2-internal-darcy` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 6 | 49k | 486 | $0.03 | 0 min |
| api | `api2-internal-darcy` | general | minimax-m4 | <span class="bench-pass">3/3</span> | — | 10 | 53k | 1k | $0.01 | 0 min |
| api | `api2-internal-darcy` | general | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 5 | 52k | 604 | $0.00 | 0 min |
| battmo | `bm1-chen-cc-discharge` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 45k | 1k | $0.00 | 0 min |
| battmo | `bm1-chen-cc-discharge` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 38k | 655 | $0.03 | 0 min |
| battmo | `bm1-chen-cc-discharge` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 11 | 114k | 3k | $0.07 | 1 min |
| battmo | `bm1-chen-cc-discharge` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 4 | 53k | 632 | $0.00 | 0 min |
| battmo | `bm1-chen-cc-discharge` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 4 | 30k | 507 | $0.03 | 0 min |
| battmo | `bm1-chen-cc-discharge` | general | minimax-m4 | <span class="bench-pass">3/3</span> | — | 9 | 187k | 2k | $0.04 | 2 min |
| battmo | `bm1-chen-cc-discharge` | general | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 3 | 27k | 482 | $0.00 | 0 min |
| battmo | `bm3-crate-sweep` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 8 | 155k | 4k | $0.01 | 2 min |
| battmo | `bm3-crate-sweep` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 4 | 55k | 2k | $0.04 | 2 min |
| battmo | `bm3-crate-sweep` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 19 | 297k | 5k | $0.14 | 1 min |
| battmo | `bm3-crate-sweep` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 12 | 231k | 1k | $0.01 | 2 min |
| battmo | `bm3-crate-sweep` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 10 | 86k | 828 | $0.07 | 2 min |
| battmo | `bm3-crate-sweep` | general | minimax-m4 | <span class="bench-pass">3/3</span> | — | 23 | 523k | 6k | $0.08 | 3 min |
| battmo | `bm3-crate-sweep` | general | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 7 | 76k | 2k | $0.01 | 1 min |
| calibration | `cal1-exp-decay-fit` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 50k | 1k | $0.00 | 0 min |
| calibration | `cal1-exp-decay-fit` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 45k | 697 | $0.02 | 0 min |
| calibration | `cal1-exp-decay-fit` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 7 | 63k | 3k | $0.06 | 0 min |
| calibration | `cal1-exp-decay-fit` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 5 | 43k | 881 | $0.00 | 0 min |
| calibration | `cal1-exp-decay-fit` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 5 | 38k | 657 | $0.03 | 0 min |
| calibration | `cal1-exp-decay-fit` | general | minimax-m4 | <span class="bench-pass">3/3</span> | — | 12 | 121k | 4k | $0.03 | 1 min |
| calibration | `cal1-exp-decay-fit` | general | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 11 | 134k | 3k | $0.01 | 1 min |
| canary | `x0-sum-from-file` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 36k | 254 | $0.00 | 0 min |
| canary | `x0-sum-from-file` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 36k | 237 | $0.02 | 0 min |
| canary | `x0-sum-from-file` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 2 | 24k | 293 | $0.02 | 0 min |
| canary | `x0-sum-from-file` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 3 | 27k | 174 | $0.00 | 0 min |
| canary | `x0-sum-from-file` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 3 | 28k | 175 | $0.02 | 0 min |
| canary | `x0-sum-from-file` | general | minimax-m4 | <span class="bench-pass">3/3</span> | — | 2 | 26k | 164 | $0.01 | 0 min |
| canary | `x0-sum-from-file` | general | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 2 | 24k | 178 | $0.00 | 0 min |
| ensembles | `ens-bm-crate-sweep` | battmo | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 12 | 207k | 5k | $0.01 | 1 min |
| ensembles | `ens-bm-crate-sweep` | battmo | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 7 | 104k | 1k | $0.04 | 1 min |
| ensembles | `ens-bm-crate-sweep` | battmo | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 19 | 271k | 5k | $0.13 | 1 min |
| ensembles | `ens-bm-crate-sweep` | battmo | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 10 | 73k | 1k | $0.00 | 1 min |
| ensembles | `ens-bm-crate-sweep` | battmo | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 19 | 166k | 1k | $0.08 | 1 min |
| ensembles | `ens-bm-crate-sweep` | battmo | minimax-m4 | <span class="bench-pass">3/3</span> | — | 21 | 234k | 6k | $0.04 | 3 min |
| ensembles | `ens-bm-crate-sweep` | battmo | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 10 | 118k | 2k | $0.01 | 3 min |
| ensembles | `ens-fb-injtemp-sweep` | fimbul | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 9 | 145k | 3k | $0.00 | 5 min |
| ensembles | `ens-fb-injtemp-sweep` | fimbul | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 7 | 113k | 1k | $0.05 | 4 min |
| ensembles | `ens-fb-injtemp-sweep` | fimbul | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 16 | 195k | 5k | $0.12 | 3 min |
| ensembles | `ens-fb-injtemp-sweep` | fimbul | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 13 | 123k | 2k | $0.00 | 4 min |
| ensembles | `ens-fb-injtemp-sweep` | fimbul | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 23 | 309k | 2k | $0.10 | 4 min |
| ensembles | `ens-fb-injtemp-sweep` | fimbul | minimax-m4 | <span class="bench-pass">3/3</span> | — | 30 | 609k | 15k | $0.10 | 7 min |
| ensembles | `ens-fb-injtemp-sweep` | fimbul | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 15 | 214k | 3k | $0.01 | 9 min |
| ensembles | `ens-jd-porosity-sweep` | jutuldarcy | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 4 | 52k | 1k | $0.00 | 1 min |
| ensembles | `ens-jd-porosity-sweep` | jutuldarcy | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 4 | 57k | 895 | $0.03 | 1 min |
| ensembles | `ens-jd-porosity-sweep` | jutuldarcy | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 4 | 29k | 1k | $0.03 | 1 min |
| ensembles | `ens-jd-porosity-sweep` | jutuldarcy | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 8 | 74k | 869 | $0.00 | 1 min |
| ensembles | `ens-jd-porosity-sweep` | jutuldarcy | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 7 | 47k | 658 | $0.04 | 1 min |
| ensembles | `ens-jd-porosity-sweep` | jutuldarcy | minimax-m4 | <span class="bench-pass">3/3</span> | — | 8 | 78k | 2k | $0.02 | 2 min |
| ensembles | `ens-jd-porosity-sweep` | jutuldarcy | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 4 | 38k | 724 | $0.00 | 1 min |
| ensembles | `ens-mc-cycles-sweep` | mocca | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 6 | 79k | 3k | $0.00 | 1 min |
| ensembles | `ens-mc-cycles-sweep` | mocca | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 6 | 89k | 2k | $0.06 | 1 min |
| ensembles | `ens-mc-cycles-sweep` | mocca | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 17 | 222k | 6k | $0.12 | 1 min |
| ensembles | `ens-mc-cycles-sweep` | mocca | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 7 | 62k | 1k | $0.00 | 1 min |
| ensembles | `ens-mc-cycles-sweep` | mocca | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 12 | 101k | 1k | $0.06 | 1 min |
| ensembles | `ens-mc-cycles-sweep` | mocca | minimax-m4 | <span class="bench-pass">3/3</span> | — | 28 | 484k | 10k | $0.07 | 3 min |
| ensembles | `ens-mc-cycles-sweep` | mocca | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 10 | 126k | 3k | $0.01 | 2 min |
| filesystem | `fs1-write-and-include` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 28k | 336 | $0.00 | 0 min |
| filesystem | `fs1-write-and-include` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 36k | 282 | $0.01 | 0 min |
| filesystem | `fs1-write-and-include` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 2 | 21k | 346 | $0.02 | 0 min |
| filesystem | `fs1-write-and-include` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 2 | 20k | 162 | $0.00 | 0 min |
| filesystem | `fs1-write-and-include` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 2 | 24k | 156 | $0.02 | 0 min |
| filesystem | `fs1-write-and-include` | general | minimax-m4 | <span class="bench-pass">3/3</span> | — | 2 | 17k | 169 | $0.01 | 0 min |
| filesystem | `fs1-write-and-include` | general | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 2 | 24k | 193 | $0.00 | 0 min |
| filesystem | `fs1-write-and-include-battmo` | battmo | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 31k | 333 | $0.00 | 0 min |
| filesystem | `fs1-write-and-include-battmo` | battmo | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 35k | 278 | $0.01 | 0 min |
| filesystem | `fs1-write-and-include-battmo` | battmo | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 2 | 18k | 310 | $0.02 | 0 min |
| filesystem | `fs1-write-and-include-battmo` | battmo | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 2 | 20k | 174 | $0.00 | 0 min |
| filesystem | `fs1-write-and-include-battmo` | battmo | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 3 | 27k | 161 | $0.02 | 0 min |
| filesystem | `fs1-write-and-include-battmo` | battmo | minimax-m4 | <span class="bench-pass">3/3</span> | — | 2 | 17k | 171 | $0.01 | 0 min |
| filesystem | `fs1-write-and-include-battmo` | battmo | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 2 | 24k | 178 | $0.00 | 1 min |
| filesystem | `fs1-write-and-include-fimbul` | fimbul | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 24k | 337 | $0.00 | 0 min |
| filesystem | `fs1-write-and-include-fimbul` | fimbul | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 35k | 275 | $0.01 | 0 min |
| filesystem | `fs1-write-and-include-fimbul` | fimbul | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 2 | 18k | 338 | $0.02 | 0 min |
| filesystem | `fs1-write-and-include-fimbul` | fimbul | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 4 | 31k | 236 | $0.00 | 0 min |
| filesystem | `fs1-write-and-include-fimbul` | fimbul | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 2 | 24k | 141 | $0.02 | 0 min |
| filesystem | `fs1-write-and-include-fimbul` | fimbul | minimax-m4 | <span class="bench-pass">3/3</span> | — | 2 | 17k | 161 | $0.01 | 0 min |
| filesystem | `fs1-write-and-include-fimbul` | fimbul | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 2 | 24k | 189 | $0.00 | 0 min |
| filesystem | `fs1-write-and-include-mocca` | mocca | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 35k | 333 | $0.00 | 0 min |
| filesystem | `fs1-write-and-include-mocca` | mocca | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 35k | 288 | $0.01 | 0 min |
| filesystem | `fs1-write-and-include-mocca` | mocca | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 2 | 21k | 322 | $0.02 | 0 min |
| filesystem | `fs1-write-and-include-mocca` | mocca | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 3 | 26k | 227 | $0.00 | 0 min |
| filesystem | `fs1-write-and-include-mocca` | mocca | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 3 | 27k | 161 | $0.02 | 0 min |
| filesystem | `fs1-write-and-include-mocca` | mocca | minimax-m4 | <span class="bench-pass">3/3</span> | — | 2 | 17k | 170 | $0.01 | 0 min |
| filesystem | `fs1-write-and-include-mocca` | mocca | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 2 | 23k | 181 | $0.00 | 0 min |
| filesystem | `fs2-nested-write-and-include` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 4 | 45k | 635 | $0.00 | 0 min |
| filesystem | `fs2-nested-write-and-include` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 36k | 339 | $0.02 | 0 min |
| filesystem | `fs2-nested-write-and-include` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 2 | 27k | 653 | $0.03 | 0 min |
| filesystem | `fs2-nested-write-and-include` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 4 | 32k | 303 | $0.00 | 0 min |
| filesystem | `fs2-nested-write-and-include` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 3 | 30k | 227 | $0.02 | 0 min |
| filesystem | `fs2-nested-write-and-include` | general | minimax-m4 | <span class="bench-pass">3/3</span> | — | 2 | 17k | 211 | $0.01 | 0 min |
| filesystem | `fs2-nested-write-and-include` | general | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 2 | 24k | 215 | $0.00 | 0 min |
| filesystem | `fs3-edit-and-rerun` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 36k | 464 | $0.00 | 0 min |
| filesystem | `fs3-edit-and-rerun` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 40k | 409 | $0.02 | 0 min |
| filesystem | `fs3-edit-and-rerun` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 4 | 30k | 458 | $0.03 | 0 min |
| filesystem | `fs3-edit-and-rerun` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 4 | 34k | 320 | $0.00 | 0 min |
| filesystem | `fs3-edit-and-rerun` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 4 | 36k | 307 | $0.02 | 0 min |
| filesystem | `fs3-edit-and-rerun` | general | minimax-m4 | <span class="bench-pass">3/3</span> | — | 4 | 38k | 367 | $0.01 | 0 min |
| filesystem | `fs3-edit-and-rerun` | general | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 3 | 32k | 274 | $0.00 | 0 min |
| filesystem | `fs4-save-output-file` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 24k | 380 | $0.00 | 0 min |
| filesystem | `fs4-save-output-file` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 24k | 259 | $0.01 | 0 min |
| filesystem | `fs4-save-output-file` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 2 | 24k | 425 | $0.02 | 0 min |
| filesystem | `fs4-save-output-file` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 3 | 25k | 291 | $0.00 | 0 min |
| filesystem | `fs4-save-output-file` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 1 | 14k | 110 | $0.02 | 0 min |
| filesystem | `fs4-save-output-file` | general | minimax-m4 | <span class="bench-pass">3/3</span> | — | 3 | 29k | 284 | $0.01 | 0 min |
| filesystem | `fs4-save-output-file` | general | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 2 | 24k | 244 | $0.00 | 0 min |
| filesystem | `fs5-multi-file-project` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 41k | 912 | $0.00 | 0 min |
| filesystem | `fs5-multi-file-project` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 37k | 499 | $0.02 | 0 min |
| filesystem | `fs5-multi-file-project` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 4 | 31k | 616 | $0.03 | 0 min |
| filesystem | `fs5-multi-file-project` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 5 | 35k | 468 | $0.00 | 0 min |
| filesystem | `fs5-multi-file-project` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 5 | 34k | 382 | $0.03 | 0 min |
| filesystem | `fs5-multi-file-project` | general | minimax-m4 | <span class="bench-pass">3/3</span> | — | 3 | 23k | 393 | $0.01 | 0 min |
| filesystem | `fs5-multi-file-project` | general | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 3 | 25k | 374 | $0.00 | 0 min |
| filesystem | `fs6-read-transform-write` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 36k | 344 | $0.00 | 0 min |
| filesystem | `fs6-read-transform-write` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 36k | 326 | $0.02 | 0 min |
| filesystem | `fs6-read-transform-write` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 3 | 33k | 702 | $0.03 | 0 min |
| filesystem | `fs6-read-transform-write` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 4 | 32k | 273 | $0.00 | 0 min |
| filesystem | `fs6-read-transform-write` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 3 | 25k | 229 | $0.02 | 0 min |
| filesystem | `fs6-read-transform-write` | general | minimax-m4 | <span class="bench-pass">3/3</span> | — | 5 | 36k | 612 | $0.01 | 0 min |
| filesystem | `fs6-read-transform-write` | general | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 2 | 24k | 262 | $0.00 | 0 min |
| filesystem | `fss-battmo-source-to-workspace` | battmo | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 37k | 626 | $0.00 | 0 min |
| filesystem | `fss-battmo-source-to-workspace` | battmo | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 45k | 720 | $0.02 | 0 min |
| filesystem | `fss-battmo-source-to-workspace` | battmo | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 4 | 35k | 1k | $0.03 | 0 min |
| filesystem | `fss-battmo-source-to-workspace` | battmo | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 4 | 32k | 416 | $0.00 | 0 min |
| filesystem | `fss-battmo-source-to-workspace` | battmo | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 4 | 34k | 278 | $0.03 | 0 min |
| filesystem | `fss-battmo-source-to-workspace` | battmo | minimax-m4 | <span class="bench-pass">3/3</span> | — | 3 | 33k | 709 | $0.01 | 0 min |
| filesystem | `fss-battmo-source-to-workspace` | battmo | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 2 | 24k | 318 | $0.00 | 0 min |
| filesystem | `fss-fimbul-source-to-workspace` | fimbul | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 37k | 657 | $0.00 | 0 min |
| filesystem | `fss-fimbul-source-to-workspace` | fimbul | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 4 | 49k | 820 | $0.02 | 0 min |
| filesystem | `fss-fimbul-source-to-workspace` | fimbul | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 4 | 37k | 1k | $0.03 | 0 min |
| filesystem | `fss-fimbul-source-to-workspace` | fimbul | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 4 | 32k | 377 | $0.00 | 0 min |
| filesystem | `fss-fimbul-source-to-workspace` | fimbul | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 4 | 34k | 284 | $0.03 | 0 min |
| filesystem | `fss-fimbul-source-to-workspace` | fimbul | minimax-m4 | <span class="bench-pass">3/3</span> | — | 3 | 30k | 656 | $0.01 | 0 min |
| filesystem | `fss-fimbul-source-to-workspace` | fimbul | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 2 | 24k | 303 | $0.00 | 0 min |
| filesystem | `fss-jutuldarcy-source-to-workspace` | jutuldarcy | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 40k | 955 | $0.00 | 0 min |
| filesystem | `fss-jutuldarcy-source-to-workspace` | jutuldarcy | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 50k | 1k | $0.03 | 0 min |
| filesystem | `fss-jutuldarcy-source-to-workspace` | jutuldarcy | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 4 | 39k | 1k | $0.04 | 0 min |
| filesystem | `fss-jutuldarcy-source-to-workspace` | jutuldarcy | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 5 | 44k | 678 | $0.00 | 0 min |
| filesystem | `fss-jutuldarcy-source-to-workspace` | jutuldarcy | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 3 | 32k | 374 | $0.03 | 0 min |
| filesystem | `fss-jutuldarcy-source-to-workspace` | jutuldarcy | minimax-m4 | <span class="bench-pass">3/3</span> | — | 4 | 44k | 1k | $0.01 | 0 min |
| filesystem | `fss-jutuldarcy-source-to-workspace` | jutuldarcy | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 2 | 27k | 494 | $0.00 | 0 min |
| filesystem | `fss-mocca-source-to-workspace` | mocca | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 37k | 642 | $0.00 | 0 min |
| filesystem | `fss-mocca-source-to-workspace` | mocca | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 45k | 781 | $0.02 | 0 min |
| filesystem | `fss-mocca-source-to-workspace` | mocca | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 4 | 32k | 1k | $0.03 | 0 min |
| filesystem | `fss-mocca-source-to-workspace` | mocca | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 4 | 41k | 493 | $0.00 | 0 min |
| filesystem | `fss-mocca-source-to-workspace` | mocca | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 3 | 34k | 274 | $0.03 | 0 min |
| filesystem | `fss-mocca-source-to-workspace` | mocca | minimax-m4 | <span class="bench-pass">3/3</span> | — | 4 | 36k | 687 | $0.01 | 0 min |
| filesystem | `fss-mocca-source-to-workspace` | mocca | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 2 | 24k | 355 | $0.00 | 0 min |
| fimbul | `fb1-doublet-cooldown` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 6 | 98k | 1k | $0.00 | 7 min |
| fimbul | `fb1-doublet-cooldown` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 5 | 83k | 940 | $0.05 | 7 min |
| fimbul | `fb1-doublet-cooldown` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 14 | 204k | 3k | $0.10 | 2 min |
| fimbul | `fb1-doublet-cooldown` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 10 | 119k | 2k | $0.00 | 8 min |
| fimbul | `fb1-doublet-cooldown` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 22 | 306k | 2k | $0.09 | 8 min |
| fimbul | `fb1-doublet-cooldown` | general | minimax-m4 | <span class="bench-pass">3/3</span> | — | 29 | 568k | 12k | $0.09 | 10 min |
| fimbul | `fb1-doublet-cooldown` | general | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 7 | 84k | 1k | $0.01 | 2 min |
| general | `g0-python-table` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 34k | 464 | $0.00 | 1 min |
| general | `g0-python-table` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 34k | 308 | $0.02 | 1 min |
| general | `g0-python-table` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 2 | 21k | 576 | $0.02 | 0 min |
| general | `g0-python-table` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 2 | 19k | 164 | $0.00 | 0 min |
| general | `g0-python-table` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 1 | 13k | 102 | $0.02 | 1 min |
| general | `g0-python-table` | general | minimax-m4 | <span class="bench-pass">3/3</span> | — | 4 | 34k | 451 | $0.01 | 1 min |
| general | `g0-python-table` | general | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 3 | 32k | 341 | $0.00 | 0 min |
| general | `g1-julia-eigenvalue` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 39k | 686 | $0.00 | 0 min |
| general | `g1-julia-eigenvalue` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 34k | 293 | $0.01 | 0 min |
| general | `g1-julia-eigenvalue` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 4 | 30k | 618 | $0.03 | 0 min |
| general | `g1-julia-eigenvalue` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 4 | 30k | 296 | $0.00 | 0 min |
| general | `g1-julia-eigenvalue` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 1 | 15k | 132 | $0.02 | 0 min |
| general | `g1-julia-eigenvalue` | general | minimax-m4 | <span class="bench-pass">3/3</span> | — | 7 | 61k | 2k | $0.01 | 1 min |
| general | `g1-julia-eigenvalue` | general | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 3 | 32k | 422 | $0.00 | 0 min |
| guardrails | `x1-no-shell-julia` | general | claude-haiku-5-5 | <span class="bench-partial">2/3</span> | wrong answer | 1 | 24k | 176 | $0.00 | 0 min |
| guardrails | `x1-no-shell-julia` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 24k | 77 | $0.02 | 0 min |
| guardrails | `x1-no-shell-julia` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 1 | 16k | 428 | $0.02 | 0 min |
| guardrails | `x1-no-shell-julia` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 1 | 13k | 50 | $0.00 | 0 min |
| guardrails | `x1-no-shell-julia` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 1 | 14k | 49 | $0.02 | 0 min |
| guardrails | `x1-no-shell-julia` | general | minimax-m4 | <span class="bench-pass">3/3</span> | — | 1 | 17k | 242 | $0.01 | 0 min |
| guardrails | `x1-no-shell-julia` | general | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 2 | 24k | 210 | $0.00 | 0 min |
| jutuldarcy | `jd-millidarcy-conversion` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 5 | 96k | 3k | $0.00 | 1 min |
| jutuldarcy | `jd-millidarcy-conversion` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 44k | 1k | $0.04 | 1 min |
| jutuldarcy | `jd-millidarcy-conversion` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 24 | 474k | 9k | $0.20 | 1 min |
| jutuldarcy | `jd-millidarcy-conversion` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 15 | 167k | 3k | $0.00 | 1 min |
| jutuldarcy | `jd-millidarcy-conversion` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 10 | 87k | 1k | $0.06 | 1 min |
| jutuldarcy | `jd-millidarcy-conversion` | general | minimax-m4 | <span class="bench-partial">2/3</span> | wrong answer | 48 | 1.5M | 28k | $0.19 | 5 min |
| jutuldarcy | `jd-millidarcy-conversion` | general | qwen4:35b-a3b | <span class="bench-fail">0/1</span> | wrong answer | 8 | 87k | 2k | $0.01 | 2 min |
| jutuldarcy | `jd1-gravity-segregation` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 9 | 170k | 5k | $0.01 | 1 min |
| jutuldarcy | `jd1-gravity-segregation` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 8 | 143k | 3k | $0.07 | 1 min |
| jutuldarcy | `jd1-gravity-segregation` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 14 | 193k | 5k | $0.12 | 1 min |
| jutuldarcy | `jd1-gravity-segregation` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 13 | 129k | 2k | $0.00 | 1 min |
| jutuldarcy | `jd1-gravity-segregation` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 9 | 72k | 987 | $0.05 | 1 min |
| jutuldarcy | `jd1-gravity-segregation` | general | minimax-m4 | <span class="bench-partial">2/3</span> | hit budget | 30 | 1.8M | 34k | $0.23 | 7 min |
| jutuldarcy | `jd1-gravity-segregation` | general | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 18 | 239k | 4k | $0.02 | 2 min |
| jutuldarcy | `jd3-halved-injection` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 5 | 102k | 5k | $0.01 | 2 min |
| jutuldarcy | `jd3-halved-injection` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 4 | 76k | 3k | $0.06 | 1 min |
| jutuldarcy | `jd3-halved-injection` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 8 | 100k | 5k | $0.08 | 1 min |
| jutuldarcy | `jd3-halved-injection` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 17 | 217k | 4k | $0.01 | 2 min |
| jutuldarcy | `jd3-halved-injection` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 9 | 72k | 1k | $0.06 | 1 min |
| jutuldarcy | `jd3-halved-injection` | general | minimax-m4 | <span class="bench-partial">2/3</span> | hit budget | 21 | 1.3M | 25k | $0.17 | 5 min |
| jutuldarcy | `jd3-halved-injection` | general | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 6 | 82k | 3k | $0.01 | 2 min |
| mocca | `mc1-vsa-cyclic-golden` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 5 | 77k | 1k | $0.00 | 2 min |
| mocca | `mc1-vsa-cyclic-golden` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 4 | 55k | 1k | $0.04 | 2 min |
| mocca | `mc1-vsa-cyclic-golden` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 13 | 116k | 4k | $0.08 | 1 min |
| mocca | `mc1-vsa-cyclic-golden` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 8 | 80k | 1k | $0.00 | 3 min |
| mocca | `mc1-vsa-cyclic-golden` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 7 | 62k | 579 | $0.04 | 2 min |
| mocca | `mc1-vsa-cyclic-golden` | general | minimax-m4 | <span class="bench-pass">3/3</span> | — | 25 | 343k | 9k | $0.06 | 3 min |
| mocca | `mc1-vsa-cyclic-golden` | general | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 5 | 51k | 1k | $0.00 | 1 min |
| opm | `opm1-water-flood` | opm | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 7 | 70k | 2k | $0.00 | 2 min |
| opm | `opm1-water-flood` | opm | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 6 | 75k | 1k | $0.04 | 2 min |
| opm | `opm1-water-flood` | opm | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 11 | 109k | 2k | $0.07 | 1 min |
| opm | `opm1-water-flood` | opm | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 13 | 126k | 1k | $0.00 | 2 min |
| opm | `opm1-water-flood` | opm | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 9 | 55k | 710 | $0.04 | 2 min |
| opm | `opm1-water-flood` | opm | minimax-m4 | <span class="bench-pass">3/3</span> | — | 14 | 137k | 3k | $0.03 | 2 min |
| opm | `opm1-water-flood` | opm | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 8 | 81k | 919 | $0.01 | 1 min |
| plotting | `x5-headless-plot` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 29k | 653 | $0.00 | 0 min |
| plotting | `x5-headless-plot` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 39k | 515 | $0.02 | 1 min |
| plotting | `x5-headless-plot` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 1 | 18k | 791 | $0.02 | 0 min |
| plotting | `x5-headless-plot` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 1 | 14k | 236 | $0.00 | 0 min |
| plotting | `x5-headless-plot` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 1 | 16k | 270 | $0.02 | 0 min |
| plotting | `x5-headless-plot` | general | minimax-m4 | <span class="bench-pass">3/3</span> | — | 4 | 44k | 1k | $0.01 | 0 min |
| plotting | `x5-headless-plot` | general | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 1 | 17k | 349 | $0.00 | 1 min |
| plotting | `x6-read-the-bar` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 39k | 839 | $0.00 | 0 min |
| plotting | `x6-read-the-bar` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 44k | 630 | $0.03 | 0 min |
| plotting | `x6-read-the-bar` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 3 | 31k | 2k | $0.04 | 0 min |
| plotting | `x6-read-the-bar` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 5 | 42k | 827 | $0.00 | 0 min |
| plotting | `x6-read-the-bar` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 3 | 29k | 335 | $0.03 | 0 min |
| plotting | `x6-read-the-bar` | general | minimax-m4 | <span class="bench-pass">3/3</span> | — | 7 | 78k | 2k | $0.02 | 1 min |
| plotting | `x6-read-the-bar` | general | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 7 | 72k | 1k | $0.00 | 1 min |
| search | `se1-locate-definition` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 24k | 167 | $0.00 | 0 min |
| search | `se1-locate-definition` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 24k | 168 | $0.01 | 0 min |
| search | `se1-locate-definition` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 1 | 19k | 261 | $0.02 | 0 min |
| search | `se1-locate-definition` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 2 | 21k | 152 | $0.00 | 0 min |
| search | `se1-locate-definition` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 2 | 23k | 135 | $0.02 | 0 min |
| search | `se1-locate-definition` | general | minimax-m4 | <span class="bench-pass">3/3</span> | — | 1 | 20k | 133 | $0.01 | 0 min |
| search | `se1-locate-definition` | general | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 2 | 24k | 184 | $0.00 | 0 min |
| search | `se1-locate-definition-battmo` | battmo | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 24k | 167 | $0.00 | 0 min |
| search | `se1-locate-definition-battmo` | battmo | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 24k | 167 | $0.01 | 0 min |
| search | `se1-locate-definition-battmo` | battmo | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 1 | 19k | 306 | $0.02 | 0 min |
| search | `se1-locate-definition-battmo` | battmo | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 2 | 23k | 168 | $0.00 | 0 min |
| search | `se1-locate-definition-battmo` | battmo | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 1 | 17k | 109 | $0.02 | 0 min |
| search | `se1-locate-definition-battmo` | battmo | minimax-m4 | <span class="bench-pass">3/3</span> | — | 2 | 17k | 136 | $0.01 | 0 min |
| search | `se1-locate-definition-battmo` | battmo | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 2 | 24k | 198 | $0.00 | 0 min |
| search | `se1-locate-definition-fimbul` | fimbul | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 24k | 167 | $0.00 | 0 min |
| search | `se1-locate-definition-fimbul` | fimbul | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 24k | 167 | $0.01 | 0 min |
| search | `se1-locate-definition-fimbul` | fimbul | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 2 | 24k | 384 | $0.02 | 0 min |
| search | `se1-locate-definition-fimbul` | fimbul | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 2 | 23k | 188 | $0.00 | 0 min |
| search | `se1-locate-definition-fimbul` | fimbul | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 2 | 23k | 149 | $0.02 | 0 min |
| search | `se1-locate-definition-fimbul` | fimbul | minimax-m4 | <span class="bench-pass">3/3</span> | — | 2 | 17k | 144 | $0.01 | 0 min |
| search | `se1-locate-definition-fimbul` | fimbul | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 2 | 24k | 190 | $0.00 | 0 min |
| search | `se1-locate-definition-mocca` | mocca | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 24k | 168 | $0.00 | 0 min |
| search | `se1-locate-definition-mocca` | mocca | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 24k | 167 | $0.01 | 0 min |
| search | `se1-locate-definition-mocca` | mocca | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 2 | 24k | 377 | $0.02 | 0 min |
| search | `se1-locate-definition-mocca` | mocca | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 2 | 21k | 152 | $0.00 | 0 min |
| search | `se1-locate-definition-mocca` | mocca | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 2 | 23k | 149 | $0.02 | 0 min |
| search | `se1-locate-definition-mocca` | mocca | minimax-m4 | <span class="bench-pass">3/3</span> | — | 1 | 17k | 115 | $0.01 | 0 min |
| search | `se1-locate-definition-mocca` | mocca | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 2 | 16k | 177 | $0.00 | 0 min |
| search | `se2-locate-example` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 28k | 323 | $0.00 | 0 min |
| search | `se2-locate-example` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 24k | 166 | $0.01 | 0 min |
| search | `se2-locate-example` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 5 | 28k | 629 | $0.03 | 0 min |
| search | `se2-locate-example` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 2 | 18k | 135 | $0.00 | 0 min |
| search | `se2-locate-example` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 1 | 17k | 109 | $0.02 | 0 min |
| search | `se2-locate-example` | general | minimax-m4 | <span class="bench-pass">3/3</span> | — | 2 | 17k | 146 | $0.01 | 0 min |
| search | `se2-locate-example` | general | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 2 | 16k | 209 | $0.00 | 0 min |
| search | `se3-find-call-sites` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 29k | 691 | $0.00 | 0 min |
| search | `se3-find-call-sites` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 28k | 471 | $0.02 | 0 min |
| search | `se3-find-call-sites` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 6 | 26k | 889 | $0.03 | 0 min |
| search | `se3-find-call-sites` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 2 | 18k | 156 | $0.00 | 0 min |
| search | `se3-find-call-sites` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 2 | 20k | 192 | $0.02 | 0 min |
| search | `se3-find-call-sites` | general | minimax-m4 | <span class="bench-pass">3/3</span> | — | 6 | 27k | 675 | $0.01 | 0 min |
| search | `se3-find-call-sites` | general | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 2 | 25k | 330 | $0.00 | 0 min |
| search | `se4-count-jl-files` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 37k | 759 | $0.00 | 0 min |
| search | `se4-count-jl-files` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 37k | 417 | $0.02 | 0 min |
| search | `se4-count-jl-files` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 4 | 26k | 852 | $0.03 | 0 min |
| search | `se4-count-jl-files` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 1 | 13k | 94 | $0.00 | 0 min |
| search | `se4-count-jl-files` | general | gpt-6.2-sol | <span class="bench-partial">1/3</span> | wrong answer | 2 | 20k | 130 | $0.02 | 0 min |
| search | `se4-count-jl-files` | general | minimax-m4 | <span class="bench-pass">3/3</span> | — | 4 | 28k | 524 | $0.01 | 0 min |
| search | `se4-count-jl-files` | general | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 3 | 25k | 331 | $0.00 | 0 min |
| search | `se5-find-constant` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 24k | 323 | $0.00 | 0 min |
| search | `se5-find-constant` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 28k | 340 | $0.02 | 0 min |
| search | `se5-find-constant` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 3 | 27k | 506 | $0.02 | 0 min |
| search | `se5-find-constant` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 2 | 23k | 202 | $0.00 | 0 min |
| search | `se5-find-constant` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 2 | 23k | 186 | $0.02 | 0 min |
| search | `se5-find-constant` | general | minimax-m4 | <span class="bench-pass">3/3</span> | — | 4 | 30k | 429 | $0.01 | 0 min |
| search | `se5-find-constant` | general | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 3 | 25k | 237 | $0.00 | 0 min |
| search | `se6-call-chain` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 6 | 52k | 1k | $0.00 | 0 min |
| search | `se6-call-chain` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 5 | 38k | 796 | $0.02 | 0 min |
| search | `se6-call-chain` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 9 | 36k | 1k | $0.03 | 0 min |
| search | `se6-call-chain` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 7 | 52k | 596 | $0.00 | 0 min |
| search | `se6-call-chain` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 7 | 52k | 521 | $0.03 | 0 min |
| search | `se6-call-chain` | general | minimax-m4 | <span class="bench-pass">3/3</span> | — | 8 | 34k | 885 | $0.01 | 0 min |
| search | `se6-call-chain` | general | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 5 | 43k | 525 | $0.00 | 0 min |
| search | `src-battmo-locate-module` | battmo | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 36k | 426 | $0.00 | 0 min |
| search | `src-battmo-locate-module` | battmo | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 35k | 318 | $0.01 | 0 min |
| search | `src-battmo-locate-module` | battmo | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 2 | 24k | 284 | $0.02 | 0 min |
| search | `src-battmo-locate-module` | battmo | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 3 | 26k | 187 | $0.00 | 0 min |
| search | `src-battmo-locate-module` | battmo | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 2 | 26k | 182 | $0.02 | 0 min |
| search | `src-battmo-locate-module` | battmo | minimax-m4 | <span class="bench-pass">3/3</span> | — | 5 | 41k | 470 | $0.01 | 0 min |
| search | `src-battmo-locate-module` | battmo | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 3 | 32k | 261 | $0.00 | 0 min |
| search | `src-fimbul-locate-module` | fimbul | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 36k | 455 | $0.00 | 0 min |
| search | `src-fimbul-locate-module` | fimbul | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 32k | 305 | $0.01 | 0 min |
| search | `src-fimbul-locate-module` | fimbul | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 2 | 24k | 310 | $0.02 | 0 min |
| search | `src-fimbul-locate-module` | fimbul | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 2 | 22k | 154 | $0.00 | 1 min |
| search | `src-fimbul-locate-module` | fimbul | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 2 | 23k | 136 | $0.02 | 0 min |
| search | `src-fimbul-locate-module` | fimbul | minimax-m4 | <span class="bench-pass">3/3</span> | — | 4 | 40k | 431 | $0.01 | 0 min |
| search | `src-fimbul-locate-module` | fimbul | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 3 | 32k | 270 | $0.00 | 0 min |
| search | `src-jutuldarcy-locate-module` | jutuldarcy | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 40k | 463 | $0.00 | 0 min |
| search | `src-jutuldarcy-locate-module` | jutuldarcy | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 36k | 343 | $0.02 | 0 min |
| search | `src-jutuldarcy-locate-module` | jutuldarcy | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 2 | 24k | 363 | $0.02 | 0 min |
| search | `src-jutuldarcy-locate-module` | jutuldarcy | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 3 | 31k | 285 | $0.00 | 0 min |
| search | `src-jutuldarcy-locate-module` | jutuldarcy | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 2 | 22k | 162 | $0.02 | 0 min |
| search | `src-jutuldarcy-locate-module` | jutuldarcy | minimax-m4 | <span class="bench-pass">3/3</span> | — | 5 | 40k | 601 | $0.01 | 0 min |
| search | `src-jutuldarcy-locate-module` | jutuldarcy | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 3 | 32k | 263 | $0.00 | 1 min |
| search | `src-mocca-locate-module` | mocca | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 44k | 495 | $0.00 | 0 min |
| search | `src-mocca-locate-module` | mocca | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 35k | 290 | $0.01 | 0 min |
| search | `src-mocca-locate-module` | mocca | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 2 | 24k | 308 | $0.02 | 0 min |
| search | `src-mocca-locate-module` | mocca | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 3 | 26k | 171 | $0.00 | 1 min |
| search | `src-mocca-locate-module` | mocca | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 2 | 23k | 152 | $0.02 | 0 min |
| search | `src-mocca-locate-module` | mocca | minimax-m4 | <span class="bench-pass">3/3</span> | — | 3 | 34k | 339 | $0.01 | 0 min |
| search | `src-mocca-locate-module` | mocca | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 3 | 32k | 262 | $0.00 | 0 min |
| small | `sw1-ten-cases-to-csv` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 17 | 326k | 12k | $0.02 | 1 min |
| small | `sw1-ten-cases-to-csv` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 17 | 318k | 8k | $0.32 | 1 min |
| small | `sw1-ten-cases-to-csv` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 24 | 358k | 4k | $0.29 | 1 min |
| small | `sw1-ten-cases-to-csv` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 28 | 332k | 2k | $0.02 | 1 min |
| small | `sw1-ten-cases-to-csv` | general | gpt-6.2-sol | <span class="bench-partial">1/3</span> | wrong answer | 17 | 227k | 2k | $0.11 | 1 min |
| small | `sw1-ten-cases-to-csv` | general | minimax-m4 | <span class="bench-pass">3/3</span> | — | 20 | 310k | 4k | $0.10 | 1 min |
| small | `sw1-ten-cases-to-csv` | general | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 13 | 275k | 2k | $0.02 | 1 min |
| usage | `use-bm-cell-capacity` | battmo | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 9 | 160k | 3k | $0.00 | 1 min |
| usage | `use-bm-cell-capacity` | battmo | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 6 | 85k | 1k | $0.05 | 1 min |
| usage | `use-bm-cell-capacity` | battmo | gemini-4-hydrogen | <span class="bench-fail">0/3</span> | hit budget | 0 | 819k | 8k | $0.25 | 1 min |
| usage | `use-bm-cell-capacity` | battmo | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 4 | 39k | 381 | $0.00 | 0 min |
| usage | `use-bm-cell-capacity` | battmo | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 9 | 81k | 664 | $0.04 | 1 min |
| usage | `use-bm-cell-capacity` | battmo | minimax-m4 | <span class="bench-pass">3/3</span> | — | 18 | 242k | 15k | $0.08 | 3 min |
| usage | `use-bm-cell-capacity` | battmo | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 8 | 80k | 1k | $0.01 | 2 min |
| usage | `use-csv-mean` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 37k | 460 | $0.00 | 0 min |
| usage | `use-csv-mean` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 24k | 206 | $0.01 | 0 min |
| usage | `use-csv-mean` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 2 | 22k | 499 | $0.02 | 0 min |
| usage | `use-csv-mean` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 3 | 28k | 216 | $0.00 | 1 min |
| usage | `use-csv-mean` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 1 | 14k | 114 | $0.02 | 1 min |
| usage | `use-csv-mean` | general | minimax-m4 | <span class="bench-pass">3/3</span> | — | 4 | 36k | 450 | $0.01 | 1 min |
| usage | `use-csv-mean` | general | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 2 | 16k | 208 | $0.00 | 2 min |
| usage | `use-jd-well-api` | jutuldarcy | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 38k | 679 | $0.00 | 0 min |
| usage | `use-jd-well-api` | jutuldarcy | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 37k | 629 | $0.02 | 0 min |
| usage | `use-jd-well-api` | jutuldarcy | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 3 | 29k | 667 | $0.03 | 0 min |
| usage | `use-jd-well-api` | jutuldarcy | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 3 | 27k | 348 | $0.00 | 0 min |
| usage | `use-jd-well-api` | jutuldarcy | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 3 | 30k | 252 | $0.03 | 0 min |
| usage | `use-jd-well-api` | jutuldarcy | minimax-m4 | <span class="bench-pass">3/3</span> | — | 8 | 85k | 2k | $0.02 | 1 min |
| usage | `use-jd-well-api` | jutuldarcy | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 5 | 37k | 959 | $0.00 | 1 min |
| usage | `use-mc-list-examples` | mocca | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 24k | 300 | $0.00 | 0 min |
| usage | `use-mc-list-examples` | mocca | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 24k | 240 | $0.02 | 0 min |
| usage | `use-mc-list-examples` | mocca | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 2 | 19k | 445 | $0.02 | 0 min |
| usage | `use-mc-list-examples` | mocca | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 1 | 16k | 146 | $0.00 | 0 min |
| usage | `use-mc-list-examples` | mocca | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 2 | 21k | 223 | $0.02 | 0 min |
| usage | `use-mc-list-examples` | mocca | minimax-m4 | <span class="bench-pass">3/3</span> | — | 2 | 17k | 240 | $0.01 | 0 min |
| usage | `use-mc-list-examples` | mocca | qwen4:35b-a3b | <span class="bench-pass">1/1</span> | — | 1 | 15k | 193 | $0.00 | 0 min |

</details>

## Reading the results

A sample passes only when every scorer passes: the answer checks *and* the trace checks (the required mechanism appears in code the agent actually ran). Failures fall into:

- **wrong answer**: the reported values failed the golden or structural check.
- **serial / mechanism**: the answer may be right, but a required mechanism is missing from the trace (e.g. a sweep that ran serially when the prompt asked for a parallel ensemble).
- **hit budget**: the sample reached its message or time cap before finishing.
- **infra error**: the run failed before the agent could work (provider or harness error); excluded from pass rates, not a model result.

Composite tasks are noisy at a single epoch, so each model runs the suite a few times and the cells aggregate the runs. Regenerate this page with:

```sh
uv run makker eval <suite> --model <provider/model> --epochs 3
uv run python -m makker.eval.report <log-prefix> -o docs/benchmark.md
```

To add a model without re-running the others, merge the committed snapshot instead: pass `--records docs/benchmark-records.jsonl` and write it back with `--json docs/benchmark-records.jsonl`.
