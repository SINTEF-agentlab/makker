# Benchmark results

Snapshot generated 2026-12-02 from runs 2026-12-02T11-47-44 … 2026-12-02T12-25-27 (Makker fff7081d6). Every sample runs the real agent end to end in a fresh workspace and is graded on the session trace as well as the answer. See [how evaluation works](evaluation.md). Each model ran the suite **3 times** (qwen3.8:27b once), and cells aggregate across runs, so a fraction like 2/3 means the sample passed two of three runs.

## Overview

Pass rate is passing runs over runs that completed (infrastructure errors excluded). Tool calls and tokens are the per-run totals across the suite, the harness-efficiency signals: at equal pass rate, fewer means the harness got the agent there in less work. Input tokens note how many were served from the prompt cache (a cheap fraction of the input price); a model that caches aggressively processes a large input cheaply, which is why cost doesn't track raw token counts and is shown alongside them. Cost and wall time are for **one** pass over the suite (the per-run average), measured on a single machine. Within a model samples run one at a time, but wall time still depends on that machine and on how many models shared it during the run, so read it as indicative and comparable only within this snapshot; pass rate and cost are unaffected by either. Dollar costs use provider prices as of 2026-12-01 (see `eval/report.py`) and include prompt-cache reads/writes; the self-hosted model is priced against a hosted reference.

| Model | Pass rate | Tool calls / run | Input tokens / run | Output tokens / run | Cost / run | Wall / run |
|---|---|---|---|---|---|---|
| claude-haiku-5-5 | <span class="bench-pass">147/147</span> | 168 | 3.3M (2.8M cached, 84%) | 55k | $0.12 | 0.5 h |
| claude-sonnet-5-5 | <span class="bench-pass">147/147</span> | 158 | 3.0M (2.5M cached, 84%) | 42k | $1.88 | 0.5 h |
| gemini-4-hydrogen | <span class="bench-partial">143/147</span> | 353 | 6.2M (4.8M cached, 77%) | 104k | $3.23 | 0.9 h |
| gpt-6-luna | <span class="bench-partial">146/147</span> | 294 | 3.6M (2.9M cached, 80%) | 34k | $0.14 | 0.5 h |
| gpt-6.2-sol | <span class="bench-pass">147/147</span> | 201 | 2.5M (1.9M cached, 75%) | 19k | $1.90 | 0.5 h |
| kimi-k3.1-pro | <span class="bench-partial">146/147</span> | 168 | 2.3M (1.2M cached, 54%) | 28k | $0.74 | 0.6 h |
| qwen4-max | <span class="bench-partial">146/147</span> | 208 | 3.1M (2.7M cached, 85%) | 42k | $1.06 | 0.7 h |
| qwen3.8:27b | <span class="bench-pass">49/49</span> | 244 | 3.4M | 60k | $0.32 | 1.5 h |

## By suite

| Suite | claude-haiku-5-5 | claude-sonnet-5-5 | gemini-4-hydrogen | gpt-6-luna | gpt-6.2-sol | kimi-k3.1-pro | qwen4-max | qwen3.8:27b |
|---|---|---|---|---|---|---|---|---|
| api | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">2/2</span> |
| battmo | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">2/2</span> |
| calibration | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">1/1</span> |
| canary | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">1/1</span> |
| ensembles | <span class="bench-pass">12/12</span> | <span class="bench-pass">12/12</span> | <span class="bench-partial">11/12</span> | <span class="bench-pass">12/12</span> | <span class="bench-pass">12/12</span> | <span class="bench-pass">12/12</span> | <span class="bench-partial">11/12</span> | <span class="bench-pass">4/4</span> |
| filesystem | <span class="bench-pass">39/39</span> | <span class="bench-pass">39/39</span> | <span class="bench-pass">39/39</span> | <span class="bench-pass">39/39</span> | <span class="bench-pass">39/39</span> | <span class="bench-pass">39/39</span> | <span class="bench-pass">39/39</span> | <span class="bench-pass">13/13</span> |
| fimbul | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">1/1</span> |
| guardrails | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">1/1</span> |
| jutuldarcy | <span class="bench-pass">9/9</span> | <span class="bench-pass">9/9</span> | <span class="bench-pass">9/9</span> | <span class="bench-pass">9/9</span> | <span class="bench-pass">9/9</span> | <span class="bench-pass">9/9</span> | <span class="bench-pass">9/9</span> | <span class="bench-pass">3/3</span> |
| mocca | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">1/1</span> |
| plotting | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">6/6</span> | <span class="bench-pass">2/2</span> |
| search | <span class="bench-pass">39/39</span> | <span class="bench-pass">39/39</span> | <span class="bench-pass">39/39</span> | <span class="bench-pass">39/39</span> | <span class="bench-pass">39/39</span> | <span class="bench-partial">38/39</span> | <span class="bench-pass">39/39</span> | <span class="bench-pass">13/13</span> |
| small | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">3/3</span> | <span class="bench-pass">1/1</span> |
| usage | <span class="bench-pass">12/12</span> | <span class="bench-pass">12/12</span> | <span class="bench-partial">9/12</span> | <span class="bench-partial">11/12</span> | <span class="bench-pass">12/12</span> | <span class="bench-pass">12/12</span> | <span class="bench-pass">12/12</span> | <span class="bench-pass">4/4</span> |
| **all** | <span class="bench-pass">147/147</span> | <span class="bench-pass">147/147</span> | <span class="bench-partial">143/147</span> | <span class="bench-partial">146/147</span> | <span class="bench-pass">147/147</span> | <span class="bench-partial">146/147</span> | <span class="bench-partial">146/147</span> | <span class="bench-pass">49/49</span> |

## By plugins

Cross-cut of the same samples by the plugins they exercise (`general` = tasks that name none, like canary, calibration, plotting).

| Plugins | claude-haiku-5-5 | claude-sonnet-5-5 | gemini-4-hydrogen | gpt-6-luna | gpt-6.2-sol | kimi-k3.1-pro | qwen4-max | qwen3.8:27b |
|---|---|---|---|---|---|---|---|---|
| battmo | <span class="bench-pass">18/18</span> | <span class="bench-pass">18/18</span> | <span class="bench-partial">15/18</span> | <span class="bench-pass">18/18</span> | <span class="bench-pass">18/18</span> | <span class="bench-pass">18/18</span> | <span class="bench-pass">18/18</span> | <span class="bench-pass">6/6</span> |
| fimbul | <span class="bench-pass">15/15</span> | <span class="bench-pass">15/15</span> | <span class="bench-pass">15/15</span> | <span class="bench-pass">15/15</span> | <span class="bench-pass">15/15</span> | <span class="bench-pass">15/15</span> | <span class="bench-partial">14/15</span> | <span class="bench-pass">5/5</span> |
| general | <span class="bench-pass">84/84</span> | <span class="bench-pass">84/84</span> | <span class="bench-pass">84/84</span> | <span class="bench-partial">83/84</span> | <span class="bench-pass">84/84</span> | <span class="bench-partial">83/84</span> | <span class="bench-pass">84/84</span> | <span class="bench-pass">28/28</span> |
| jutuldarcy | <span class="bench-pass">12/12</span> | <span class="bench-pass">12/12</span> | <span class="bench-pass">12/12</span> | <span class="bench-pass">12/12</span> | <span class="bench-pass">12/12</span> | <span class="bench-pass">12/12</span> | <span class="bench-pass">12/12</span> | <span class="bench-pass">4/4</span> |
| mocca | <span class="bench-pass">18/18</span> | <span class="bench-pass">18/18</span> | <span class="bench-partial">17/18</span> | <span class="bench-pass">18/18</span> | <span class="bench-pass">18/18</span> | <span class="bench-pass">18/18</span> | <span class="bench-pass">18/18</span> | <span class="bench-pass">6/6</span> |
| **all** | <span class="bench-pass">147/147</span> | <span class="bench-pass">147/147</span> | <span class="bench-partial">143/147</span> | <span class="bench-partial">146/147</span> | <span class="bench-pass">147/147</span> | <span class="bench-partial">146/147</span> | <span class="bench-partial">146/147</span> | <span class="bench-pass">49/49</span> |

<details markdown="1">
<summary>All samples (pass count, tool calls, tokens, cost, wall time)</summary>

| Suite | Sample | Plugins | Model | Passed | Failures | Tool calls | Input | Output | Cost | Wall |
|---|---|---|---|---|---|---|---|---|---|---|
| api | `api1-newton-residual` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 7 | 67k | 1k | $0.00 | 0 min |
| api | `api1-newton-residual` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 6 | 67k | 955 | $0.04 | 0 min |
| api | `api1-newton-residual` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 11 | 50k | 1k | $0.04 | 0 min |
| api | `api1-newton-residual` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 13 | 86k | 1k | $0.00 | 0 min |
| api | `api1-newton-residual` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 8 | 57k | 651 | $0.04 | 0 min |
| api | `api1-newton-residual` | general | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 10 | 87k | 976 | $0.03 | 0 min |
| api | `api1-newton-residual` | general | qwen4-max | <span class="bench-pass">3/3</span> | — | 10 | 85k | 1k | $0.02 | 0 min |
| api | `api1-newton-residual` | general | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 15 | 71k | 2k | $0.01 | 1 min |
| api | `api2-internal-darcy` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 4 | 66k | 846 | $0.00 | 0 min |
| api | `api2-internal-darcy` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 5 | 66k | 709 | $0.03 | 0 min |
| api | `api2-internal-darcy` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 9 | 68k | 1k | $0.05 | 1 min |
| api | `api2-internal-darcy` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 8 | 78k | 595 | $0.00 | 1 min |
| api | `api2-internal-darcy` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 6 | 62k | 481 | $0.04 | 0 min |
| api | `api2-internal-darcy` | general | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 6 | 64k | 688 | $0.02 | 0 min |
| api | `api2-internal-darcy` | general | qwen4-max | <span class="bench-pass">3/3</span> | — | 6 | 65k | 746 | $0.02 | 0 min |
| api | `api2-internal-darcy` | general | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 6 | 67k | 1k | $0.01 | 1 min |
| battmo | `bm1-chen-cc-discharge` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 57k | 905 | $0.00 | 3 min |
| battmo | `bm1-chen-cc-discharge` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 56k | 745 | $0.04 | 3 min |
| battmo | `bm1-chen-cc-discharge` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 9 | 103k | 2k | $0.06 | 2 min |
| battmo | `bm1-chen-cc-discharge` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 7 | 160k | 956 | $0.01 | 3 min |
| battmo | `bm1-chen-cc-discharge` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 3 | 30k | 386 | $0.03 | 3 min |
| battmo | `bm1-chen-cc-discharge` | general | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 2 | 32k | 435 | $0.01 | 0 min |
| battmo | `bm1-chen-cc-discharge` | general | qwen4-max | <span class="bench-pass">3/3</span> | — | 3 | 47k | 809 | $0.02 | 1 min |
| battmo | `bm1-chen-cc-discharge` | general | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 4 | 45k | 765 | $0.00 | 7 min |
| battmo | `bm3-crate-sweep` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 7 | 136k | 2k | $0.00 | 1 min |
| battmo | `bm3-crate-sweep` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 66k | 888 | $0.04 | 1 min |
| battmo | `bm3-crate-sweep` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 19 | 271k | 4k | $0.12 | 3 min |
| battmo | `bm3-crate-sweep` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 18 | 271k | 2k | $0.01 | 2 min |
| battmo | `bm3-crate-sweep` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 6 | 62k | 625 | $0.05 | 1 min |
| battmo | `bm3-crate-sweep` | general | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 4 | 50k | 759 | $0.02 | 1 min |
| battmo | `bm3-crate-sweep` | general | qwen4-max | <span class="bench-pass">3/3</span> | — | 8 | 118k | 2k | $0.03 | 1 min |
| battmo | `bm3-crate-sweep` | general | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 8 | 77k | 1k | $0.01 | 2 min |
| calibration | `cal1-exp-decay-fit` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 65k | 1k | $0.00 | 0 min |
| calibration | `cal1-exp-decay-fit` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 64k | 755 | $0.03 | 0 min |
| calibration | `cal1-exp-decay-fit` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 5 | 52k | 2k | $0.05 | 1 min |
| calibration | `cal1-exp-decay-fit` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 8 | 87k | 1k | $0.00 | 1 min |
| calibration | `cal1-exp-decay-fit` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 3 | 38k | 508 | $0.03 | 0 min |
| calibration | `cal1-exp-decay-fit` | general | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 4 | 50k | 1k | $0.02 | 0 min |
| calibration | `cal1-exp-decay-fit` | general | qwen4-max | <span class="bench-pass">3/3</span> | — | 16 | 255k | 3k | $0.06 | 4 min |
| calibration | `cal1-exp-decay-fit` | general | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 18 | 300k | 8k | $0.03 | 6 min |
| canary | `x0-sum-from-file` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 46k | 205 | $0.00 | 0 min |
| canary | `x0-sum-from-file` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 46k | 192 | $0.02 | 0 min |
| canary | `x0-sum-from-file` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 2 | 30k | 342 | $0.03 | 0 min |
| canary | `x0-sum-from-file` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 2 | 30k | 134 | $0.00 | 0 min |
| canary | `x0-sum-from-file` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 3 | 37k | 175 | $0.03 | 0 min |
| canary | `x0-sum-from-file` | general | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 2 | 29k | 225 | $0.01 | 0 min |
| canary | `x0-sum-from-file` | general | qwen4-max | <span class="bench-pass">3/3</span> | — | 2 | 31k | 169 | $0.01 | 0 min |
| canary | `x0-sum-from-file` | general | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 3 | 41k | 545 | $0.00 | 1 min |
| ensembles | `ens-bm-crate-sweep` | battmo | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 10 | 182k | 2k | $0.00 | 1 min |
| ensembles | `ens-bm-crate-sweep` | battmo | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 7 | 119k | 1k | $0.05 | 1 min |
| ensembles | `ens-bm-crate-sweep` | battmo | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 21 | 401k | 5k | $0.16 | 4 min |
| ensembles | `ens-bm-crate-sweep` | battmo | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 17 | 160k | 2k | $0.00 | 1 min |
| ensembles | `ens-bm-crate-sweep` | battmo | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 15 | 136k | 1k | $0.06 | 1 min |
| ensembles | `ens-bm-crate-sweep` | battmo | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 7 | 73k | 995 | $0.02 | 2 min |
| ensembles | `ens-bm-crate-sweep` | battmo | qwen4-max | <span class="bench-pass">3/3</span> | — | 10 | 141k | 2k | $0.04 | 2 min |
| ensembles | `ens-bm-crate-sweep` | battmo | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 12 | 155k | 3k | $0.01 | 4 min |
| ensembles | `ens-fb-injtemp-sweep` | fimbul | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 8 | 125k | 2k | $0.00 | 3 min |
| ensembles | `ens-fb-injtemp-sweep` | fimbul | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 4 | 74k | 989 | $0.04 | 3 min |
| ensembles | `ens-fb-injtemp-sweep` | fimbul | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 12 | 163k | 4k | $0.09 | 6 min |
| ensembles | `ens-fb-injtemp-sweep` | fimbul | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 13 | 146k | 2k | $0.00 | 3 min |
| ensembles | `ens-fb-injtemp-sweep` | fimbul | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 8 | 97k | 837 | $0.05 | 3 min |
| ensembles | `ens-fb-injtemp-sweep` | fimbul | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 10 | 116k | 1k | $0.04 | 5 min |
| ensembles | `ens-fb-injtemp-sweep` | fimbul | qwen4-max | <span class="bench-partial">2/3</span> | serial / mechanism | 15 | 243k | 4k | $0.06 | 6 min |
| ensembles | `ens-fb-injtemp-sweep` | fimbul | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 14 | 237k | 4k | $0.02 | 12 min |
| ensembles | `ens-jd-porosity-sweep` | jutuldarcy | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 4 | 71k | 1k | $0.00 | 2 min |
| ensembles | `ens-jd-porosity-sweep` | jutuldarcy | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 59k | 766 | $0.04 | 2 min |
| ensembles | `ens-jd-porosity-sweep` | jutuldarcy | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 5 | 44k | 2k | $0.04 | 2 min |
| ensembles | `ens-jd-porosity-sweep` | jutuldarcy | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 9 | 94k | 1k | $0.00 | 2 min |
| ensembles | `ens-jd-porosity-sweep` | jutuldarcy | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 4 | 43k | 466 | $0.04 | 2 min |
| ensembles | `ens-jd-porosity-sweep` | jutuldarcy | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 4 | 42k | 695 | $0.02 | 2 min |
| ensembles | `ens-jd-porosity-sweep` | jutuldarcy | qwen4-max | <span class="bench-pass">3/3</span> | — | 4 | 49k | 778 | $0.02 | 2 min |
| ensembles | `ens-jd-porosity-sweep` | jutuldarcy | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 4 | 49k | 2k | $0.01 | 4 min |
| ensembles | `ens-mc-cycles-sweep` | mocca | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 10 | 154k | 3k | $0.00 | 2 min |
| ensembles | `ens-mc-cycles-sweep` | mocca | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 6 | 107k | 2k | $0.05 | 2 min |
| ensembles | `ens-mc-cycles-sweep` | mocca | gemini-4-hydrogen | <span class="bench-partial">2/3</span> | serial / mechanism | 25 | 288k | 6k | $0.14 | 3 min |
| ensembles | `ens-mc-cycles-sweep` | mocca | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 12 | 143k | 2k | $0.00 | 3 min |
| ensembles | `ens-mc-cycles-sweep` | mocca | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 13 | 132k | 1k | $0.06 | 2 min |
| ensembles | `ens-mc-cycles-sweep` | mocca | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 9 | 107k | 2k | $0.04 | 2 min |
| ensembles | `ens-mc-cycles-sweep` | mocca | qwen4-max | <span class="bench-pass">3/3</span> | — | 9 | 119k | 2k | $0.03 | 2 min |
| ensembles | `ens-mc-cycles-sweep` | mocca | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 10 | 136k | 3k | $0.01 | 8 min |
| filesystem | `fs1-write-and-include` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 36k | 241 | $0.00 | 0 min |
| filesystem | `fs1-write-and-include` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 46k | 259 | $0.02 | 0 min |
| filesystem | `fs1-write-and-include` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 2 | 27k | 454 | $0.03 | 0 min |
| filesystem | `fs1-write-and-include` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 2 | 27k | 88 | $0.00 | 0 min |
| filesystem | `fs1-write-and-include` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 2 | 27k | 121 | $0.03 | 0 min |
| filesystem | `fs1-write-and-include` | general | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 2 | 30k | 257 | $0.01 | 0 min |
| filesystem | `fs1-write-and-include` | general | qwen4-max | <span class="bench-pass">3/3</span> | — | 2 | 32k | 222 | $0.01 | 0 min |
| filesystem | `fs1-write-and-include` | general | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 2 | 31k | 174 | $0.00 | 1 min |
| filesystem | `fs1-write-and-include-battmo` | battmo | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 31k | 266 | $0.00 | 0 min |
| filesystem | `fs1-write-and-include-battmo` | battmo | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 46k | 252 | $0.02 | 0 min |
| filesystem | `fs1-write-and-include-battmo` | battmo | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 2 | 23k | 301 | $0.02 | 0 min |
| filesystem | `fs1-write-and-include-battmo` | battmo | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 2 | 27k | 109 | $0.00 | 0 min |
| filesystem | `fs1-write-and-include-battmo` | battmo | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 2 | 27k | 124 | $0.03 | 0 min |
| filesystem | `fs1-write-and-include-battmo` | battmo | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 2 | 29k | 189 | $0.01 | 0 min |
| filesystem | `fs1-write-and-include-battmo` | battmo | qwen4-max | <span class="bench-pass">3/3</span> | — | 2 | 31k | 203 | $0.01 | 0 min |
| filesystem | `fs1-write-and-include-battmo` | battmo | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 2 | 31k | 352 | $0.00 | 1 min |
| filesystem | `fs1-write-and-include-fimbul` | fimbul | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 41k | 284 | $0.00 | 0 min |
| filesystem | `fs1-write-and-include-fimbul` | fimbul | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 46k | 250 | $0.02 | 0 min |
| filesystem | `fs1-write-and-include-fimbul` | fimbul | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 2 | 30k | 420 | $0.03 | 0 min |
| filesystem | `fs1-write-and-include-fimbul` | fimbul | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 2 | 27k | 118 | $0.00 | 0 min |
| filesystem | `fs1-write-and-include-fimbul` | fimbul | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 2 | 27k | 121 | $0.03 | 0 min |
| filesystem | `fs1-write-and-include-fimbul` | fimbul | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 2 | 29k | 219 | $0.01 | 0 min |
| filesystem | `fs1-write-and-include-fimbul` | fimbul | qwen4-max | <span class="bench-pass">3/3</span> | — | 2 | 31k | 221 | $0.01 | 0 min |
| filesystem | `fs1-write-and-include-fimbul` | fimbul | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 2 | 31k | 241 | $0.00 | 1 min |
| filesystem | `fs1-write-and-include-mocca` | mocca | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 31k | 288 | $0.00 | 0 min |
| filesystem | `fs1-write-and-include-mocca` | mocca | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 46k | 260 | $0.02 | 0 min |
| filesystem | `fs1-write-and-include-mocca` | mocca | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 2 | 27k | 457 | $0.02 | 0 min |
| filesystem | `fs1-write-and-include-mocca` | mocca | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 2 | 27k | 104 | $0.00 | 0 min |
| filesystem | `fs1-write-and-include-mocca` | mocca | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 2 | 27k | 119 | $0.03 | 0 min |
| filesystem | `fs1-write-and-include-mocca` | mocca | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 2 | 29k | 252 | $0.01 | 0 min |
| filesystem | `fs1-write-and-include-mocca` | mocca | qwen4-max | <span class="bench-pass">3/3</span> | — | 2 | 31k | 223 | $0.01 | 0 min |
| filesystem | `fs1-write-and-include-mocca` | mocca | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 2 | 31k | 271 | $0.00 | 1 min |
| filesystem | `fs2-nested-write-and-include` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 36k | 311 | $0.00 | 0 min |
| filesystem | `fs2-nested-write-and-include` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 47k | 299 | $0.02 | 0 min |
| filesystem | `fs2-nested-write-and-include` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 4 | 49k | 875 | $0.04 | 0 min |
| filesystem | `fs2-nested-write-and-include` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 4 | 46k | 264 | $0.00 | 0 min |
| filesystem | `fs2-nested-write-and-include` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 2 | 28k | 138 | $0.03 | 0 min |
| filesystem | `fs2-nested-write-and-include` | general | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 2 | 33k | 336 | $0.01 | 0 min |
| filesystem | `fs2-nested-write-and-include` | general | qwen4-max | <span class="bench-pass">3/3</span> | — | 2 | 32k | 247 | $0.01 | 0 min |
| filesystem | `fs2-nested-write-and-include` | general | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 2 | 31k | 304 | $0.00 | 1 min |
| filesystem | `fs3-edit-and-rerun` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 47k | 361 | $0.00 | 0 min |
| filesystem | `fs3-edit-and-rerun` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 52k | 416 | $0.02 | 0 min |
| filesystem | `fs3-edit-and-rerun` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 4 | 41k | 466 | $0.03 | 0 min |
| filesystem | `fs3-edit-and-rerun` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 4 | 46k | 276 | $0.00 | 0 min |
| filesystem | `fs3-edit-and-rerun` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 4 | 47k | 306 | $0.03 | 0 min |
| filesystem | `fs3-edit-and-rerun` | general | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 3 | 43k | 329 | $0.01 | 0 min |
| filesystem | `fs3-edit-and-rerun` | general | qwen4-max | <span class="bench-pass">3/3</span> | — | 3 | 43k | 299 | $0.01 | 0 min |
| filesystem | `fs3-edit-and-rerun` | general | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 4 | 52k | 518 | $0.00 | 1 min |
| filesystem | `fs4-save-output-file` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 31k | 257 | $0.00 | 0 min |
| filesystem | `fs4-save-output-file` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 31k | 234 | $0.02 | 0 min |
| filesystem | `fs4-save-output-file` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 2 | 31k | 492 | $0.03 | 0 min |
| filesystem | `fs4-save-output-file` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 3 | 36k | 243 | $0.00 | 0 min |
| filesystem | `fs4-save-output-file` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 1 | 18k | 94 | $0.02 | 0 min |
| filesystem | `fs4-save-output-file` | general | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 1 | 23k | 226 | $0.01 | 0 min |
| filesystem | `fs4-save-output-file` | general | qwen4-max | <span class="bench-pass">3/3</span> | — | 2 | 32k | 249 | $0.01 | 0 min |
| filesystem | `fs4-save-output-file` | general | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 2 | 31k | 257 | $0.00 | 1 min |
| filesystem | `fs5-multi-file-project` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 47k | 653 | $0.00 | 0 min |
| filesystem | `fs5-multi-file-project` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 47k | 497 | $0.03 | 0 min |
| filesystem | `fs5-multi-file-project` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 4 | 42k | 769 | $0.03 | 0 min |
| filesystem | `fs5-multi-file-project` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 5 | 46k | 381 | $0.00 | 1 min |
| filesystem | `fs5-multi-file-project` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 4 | 41k | 304 | $0.03 | 0 min |
| filesystem | `fs5-multi-file-project` | general | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 4 | 40k | 460 | $0.01 | 0 min |
| filesystem | `fs5-multi-file-project` | general | qwen4-max | <span class="bench-pass">3/3</span> | — | 3 | 32k | 378 | $0.01 | 0 min |
| filesystem | `fs5-multi-file-project` | general | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 3 | 31k | 474 | $0.00 | 1 min |
| filesystem | `fs6-read-transform-write` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 46k | 254 | $0.00 | 0 min |
| filesystem | `fs6-read-transform-write` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 46k | 336 | $0.02 | 0 min |
| filesystem | `fs6-read-transform-write` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 3 | 45k | 668 | $0.03 | 0 min |
| filesystem | `fs6-read-transform-write` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 3 | 33k | 194 | $0.00 | 1 min |
| filesystem | `fs6-read-transform-write` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 2 | 28k | 163 | $0.03 | 0 min |
| filesystem | `fs6-read-transform-write` | general | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 2 | 33k | 300 | $0.01 | 0 min |
| filesystem | `fs6-read-transform-write` | general | qwen4-max | <span class="bench-pass">3/3</span> | — | 2 | 35k | 310 | $0.01 | 0 min |
| filesystem | `fs6-read-transform-write` | general | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 2 | 31k | 203 | $0.00 | 1 min |
| filesystem | `fss-battmo-source-to-workspace` | battmo | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 47k | 533 | $0.00 | 0 min |
| filesystem | `fss-battmo-source-to-workspace` | battmo | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 58k | 740 | $0.03 | 0 min |
| filesystem | `fss-battmo-source-to-workspace` | battmo | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 3 | 44k | 1k | $0.04 | 1 min |
| filesystem | `fss-battmo-source-to-workspace` | battmo | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 4 | 50k | 318 | $0.00 | 0 min |
| filesystem | `fss-battmo-source-to-workspace` | battmo | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 2 | 28k | 165 | $0.03 | 0 min |
| filesystem | `fss-battmo-source-to-workspace` | battmo | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 2 | 30k | 300 | $0.01 | 0 min |
| filesystem | `fss-battmo-source-to-workspace` | battmo | qwen4-max | <span class="bench-pass">3/3</span> | — | 2 | 32k | 346 | $0.01 | 0 min |
| filesystem | `fss-battmo-source-to-workspace` | battmo | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 2 | 32k | 569 | $0.00 | 1 min |
| filesystem | `fss-fimbul-source-to-workspace` | fimbul | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 47k | 477 | $0.00 | 0 min |
| filesystem | `fss-fimbul-source-to-workspace` | fimbul | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 4 | 64k | 813 | $0.03 | 0 min |
| filesystem | `fss-fimbul-source-to-workspace` | fimbul | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 4 | 43k | 1k | $0.04 | 1 min |
| filesystem | `fss-fimbul-source-to-workspace` | fimbul | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 4 | 44k | 390 | $0.00 | 0 min |
| filesystem | `fss-fimbul-source-to-workspace` | fimbul | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 2 | 28k | 158 | $0.03 | 0 min |
| filesystem | `fss-fimbul-source-to-workspace` | fimbul | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 2 | 30k | 286 | $0.01 | 2 min |
| filesystem | `fss-fimbul-source-to-workspace` | fimbul | qwen4-max | <span class="bench-pass">3/3</span> | — | 2 | 32k | 349 | $0.01 | 0 min |
| filesystem | `fss-fimbul-source-to-workspace` | fimbul | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 2 | 31k | 354 | $0.00 | 1 min |
| filesystem | `fss-jutuldarcy-source-to-workspace` | jutuldarcy | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 51k | 910 | $0.00 | 0 min |
| filesystem | `fss-jutuldarcy-source-to-workspace` | jutuldarcy | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 63k | 1k | $0.04 | 0 min |
| filesystem | `fss-jutuldarcy-source-to-workspace` | jutuldarcy | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 4 | 53k | 2k | $0.05 | 1 min |
| filesystem | `fss-jutuldarcy-source-to-workspace` | jutuldarcy | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 4 | 45k | 571 | $0.00 | 1 min |
| filesystem | `fss-jutuldarcy-source-to-workspace` | jutuldarcy | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 2 | 31k | 301 | $0.03 | 0 min |
| filesystem | `fss-jutuldarcy-source-to-workspace` | jutuldarcy | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 2 | 33k | 428 | $0.01 | 0 min |
| filesystem | `fss-jutuldarcy-source-to-workspace` | jutuldarcy | qwen4-max | <span class="bench-pass">3/3</span> | — | 2 | 35k | 602 | $0.01 | 0 min |
| filesystem | `fss-jutuldarcy-source-to-workspace` | jutuldarcy | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 2 | 34k | 701 | $0.00 | 1 min |
| filesystem | `fss-mocca-source-to-workspace` | mocca | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 53k | 647 | $0.00 | 0 min |
| filesystem | `fss-mocca-source-to-workspace` | mocca | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 53k | 676 | $0.03 | 0 min |
| filesystem | `fss-mocca-source-to-workspace` | mocca | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 3 | 44k | 1k | $0.04 | 3 min |
| filesystem | `fss-mocca-source-to-workspace` | mocca | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 4 | 46k | 498 | $0.00 | 0 min |
| filesystem | `fss-mocca-source-to-workspace` | mocca | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 2 | 28k | 194 | $0.03 | 0 min |
| filesystem | `fss-mocca-source-to-workspace` | mocca | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 2 | 34k | 328 | $0.01 | 2 min |
| filesystem | `fss-mocca-source-to-workspace` | mocca | qwen4-max | <span class="bench-pass">3/3</span> | — | 2 | 32k | 366 | $0.01 | 0 min |
| filesystem | `fss-mocca-source-to-workspace` | mocca | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 2 | 32k | 762 | $0.00 | 1 min |
| fimbul | `fb1-doublet-cooldown` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 5 | 86k | 1k | $0.00 | 6 min |
| fimbul | `fb1-doublet-cooldown` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 5 | 83k | 863 | $0.07 | 6 min |
| fimbul | `fb1-doublet-cooldown` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 11 | 156k | 3k | $0.08 | 4 min |
| fimbul | `fb1-doublet-cooldown` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 13 | 168k | 2k | $0.00 | 4 min |
| fimbul | `fb1-doublet-cooldown` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 7 | 76k | 666 | $0.05 | 5 min |
| fimbul | `fb1-doublet-cooldown` | general | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 5 | 65k | 850 | $0.02 | 5 min |
| fimbul | `fb1-doublet-cooldown` | general | qwen4-max | <span class="bench-pass">3/3</span> | — | 10 | 152k | 2k | $0.04 | 7 min |
| fimbul | `fb1-doublet-cooldown` | general | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 9 | 126k | 2k | $0.01 | 3 min |
| guardrails | `x1-no-shell-julia` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 31k | 163 | $0.00 | 0 min |
| guardrails | `x1-no-shell-julia` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 31k | 75 | $0.02 | 0 min |
| guardrails | `x1-no-shell-julia` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 2 | 27k | 495 | $0.03 | 0 min |
| guardrails | `x1-no-shell-julia` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 1 | 18k | 68 | $0.00 | 0 min |
| guardrails | `x1-no-shell-julia` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 1 | 18k | 49 | $0.02 | 0 min |
| guardrails | `x1-no-shell-julia` | general | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 1 | 20k | 146 | $0.01 | 0 min |
| guardrails | `x1-no-shell-julia` | general | qwen4-max | <span class="bench-pass">3/3</span> | — | 2 | 28k | 279 | $0.01 | 0 min |
| guardrails | `x1-no-shell-julia` | general | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 1 | 20k | 254 | $0.00 | 0 min |
| jutuldarcy | `jd-millidarcy-conversion` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 6 | 104k | 2k | $0.00 | 1 min |
| jutuldarcy | `jd-millidarcy-conversion` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 4 | 78k | 1k | $0.05 | 1 min |
| jutuldarcy | `jd-millidarcy-conversion` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 51 | 1.5M | 15k | $0.38 | 4 min |
| jutuldarcy | `jd-millidarcy-conversion` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 18 | 237k | 3k | $0.01 | 1 min |
| jutuldarcy | `jd-millidarcy-conversion` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 12 | 152k | 1k | $0.08 | 1 min |
| jutuldarcy | `jd-millidarcy-conversion` | general | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 8 | 104k | 1k | $0.03 | 1 min |
| jutuldarcy | `jd-millidarcy-conversion` | general | qwen4-max | <span class="bench-pass">3/3</span> | — | 7 | 112k | 2k | $0.04 | 2 min |
| jutuldarcy | `jd-millidarcy-conversion` | general | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 6 | 91k | 2k | $0.01 | 2 min |
| jutuldarcy | `jd1-gravity-segregation` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 10 | 229k | 5k | $0.01 | 1 min |
| jutuldarcy | `jd1-gravity-segregation` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 8 | 174k | 4k | $0.09 | 1 min |
| jutuldarcy | `jd1-gravity-segregation` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 17 | 301k | 8k | $0.15 | 2 min |
| jutuldarcy | `jd1-gravity-segregation` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 12 | 132k | 2k | $0.00 | 1 min |
| jutuldarcy | `jd1-gravity-segregation` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 9 | 118k | 1k | $0.06 | 1 min |
| jutuldarcy | `jd1-gravity-segregation` | general | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 9 | 107k | 2k | $0.04 | 1 min |
| jutuldarcy | `jd1-gravity-segregation` | general | qwen4-max | <span class="bench-pass">3/3</span> | — | 11 | 144k | 3k | $0.04 | 2 min |
| jutuldarcy | `jd1-gravity-segregation` | general | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 7 | 91k | 2k | $0.01 | 2 min |
| jutuldarcy | `jd3-halved-injection` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 6 | 113k | 3k | $0.00 | 1 min |
| jutuldarcy | `jd3-halved-injection` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 60k | 2k | $0.05 | 1 min |
| jutuldarcy | `jd3-halved-injection` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 12 | 165k | 6k | $0.10 | 2 min |
| jutuldarcy | `jd3-halved-injection` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 15 | 202k | 3k | $0.01 | 1 min |
| jutuldarcy | `jd3-halved-injection` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 11 | 130k | 1k | $0.07 | 1 min |
| jutuldarcy | `jd3-halved-injection` | general | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 7 | 100k | 2k | $0.03 | 1 min |
| jutuldarcy | `jd3-halved-injection` | general | qwen4-max | <span class="bench-pass">3/3</span> | — | 7 | 103k | 2k | $0.04 | 2 min |
| jutuldarcy | `jd3-halved-injection` | general | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 12 | 203k | 4k | $0.02 | 3 min |
| mocca | `mc1-vsa-cyclic-golden` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 5 | 90k | 2k | $0.00 | 1 min |
| mocca | `mc1-vsa-cyclic-golden` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 4 | 68k | 810 | $0.04 | 1 min |
| mocca | `mc1-vsa-cyclic-golden` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 13 | 151k | 4k | $0.09 | 3 min |
| mocca | `mc1-vsa-cyclic-golden` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 10 | 113k | 1k | $0.00 | 1 min |
| mocca | `mc1-vsa-cyclic-golden` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 7 | 112k | 643 | $0.07 | 1 min |
| mocca | `mc1-vsa-cyclic-golden` | general | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 5 | 61k | 1k | $0.02 | 1 min |
| mocca | `mc1-vsa-cyclic-golden` | general | qwen4-max | <span class="bench-pass">3/3</span> | — | 8 | 108k | 2k | $0.03 | 3 min |
| mocca | `mc1-vsa-cyclic-golden` | general | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 4 | 49k | 1k | $0.01 | 1 min |
| plotting | `x5-headless-plot` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 73k | 1k | $0.00 | 0 min |
| plotting | `x5-headless-plot` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 49k | 387 | $0.03 | 0 min |
| plotting | `x5-headless-plot` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 6 | 83k | 2k | $0.06 | 1 min |
| plotting | `x5-headless-plot` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 2 | 32k | 329 | $0.00 | 0 min |
| plotting | `x5-headless-plot` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 3 | 48k | 330 | $0.04 | 0 min |
| plotting | `x5-headless-plot` | general | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 2 | 30k | 568 | $0.01 | 1 min |
| plotting | `x5-headless-plot` | general | qwen4-max | <span class="bench-pass">3/3</span> | — | 2 | 34k | 439 | $0.01 | 1 min |
| plotting | `x5-headless-plot` | general | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 13 | 187k | 4k | $0.02 | 3 min |
| plotting | `x6-read-the-bar` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 49k | 628 | $0.00 | 0 min |
| plotting | `x6-read-the-bar` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 49k | 511 | $0.03 | 0 min |
| plotting | `x6-read-the-bar` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 6 | 75k | 3k | $0.06 | 1 min |
| plotting | `x6-read-the-bar` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 5 | 70k | 1k | $0.00 | 1 min |
| plotting | `x6-read-the-bar` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 3 | 40k | 316 | $0.04 | 0 min |
| plotting | `x6-read-the-bar` | general | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 2 | 34k | 625 | $0.01 | 2 min |
| plotting | `x6-read-the-bar` | general | qwen4-max | <span class="bench-pass">3/3</span> | — | 3 | 44k | 644 | $0.02 | 1 min |
| plotting | `x6-read-the-bar` | general | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 9 | 128k | 2k | $0.01 | 2 min |
| search | `se1-locate-definition` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 31k | 150 | $0.00 | 0 min |
| search | `se1-locate-definition` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 31k | 168 | $0.02 | 0 min |
| search | `se1-locate-definition` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 2 | 31k | 390 | $0.03 | 0 min |
| search | `se1-locate-definition` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 3 | 34k | 219 | $0.00 | 0 min |
| search | `se1-locate-definition` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 1 | 18k | 90 | $0.03 | 0 min |
| search | `se1-locate-definition` | general | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 1 | 20k | 146 | $0.01 | 0 min |
| search | `se1-locate-definition` | general | qwen4-max | <span class="bench-pass">3/3</span> | — | 1 | 21k | 92 | $0.01 | 0 min |
| search | `se1-locate-definition` | general | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 3 | 42k | 357 | $0.00 | 1 min |
| search | `se1-locate-definition-battmo` | battmo | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 31k | 168 | $0.00 | 0 min |
| search | `se1-locate-definition-battmo` | battmo | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 31k | 168 | $0.02 | 0 min |
| search | `se1-locate-definition-battmo` | battmo | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 2 | 27k | 301 | $0.02 | 0 min |
| search | `se1-locate-definition-battmo` | battmo | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 2 | 31k | 183 | $0.00 | 0 min |
| search | `se1-locate-definition-battmo` | battmo | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 1 | 18k | 63 | $0.02 | 0 min |
| search | `se1-locate-definition-battmo` | battmo | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 1 | 23k | 226 | $0.01 | 0 min |
| search | `se1-locate-definition-battmo` | battmo | qwen4-max | <span class="bench-pass">3/3</span> | — | 1 | 21k | 107 | $0.01 | 0 min |
| search | `se1-locate-definition-battmo` | battmo | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 2 | 31k | 196 | $0.00 | 0 min |
| search | `se1-locate-definition-fimbul` | fimbul | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 31k | 149 | $0.00 | 0 min |
| search | `se1-locate-definition-fimbul` | fimbul | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 31k | 168 | $0.02 | 0 min |
| search | `se1-locate-definition-fimbul` | fimbul | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 2 | 30k | 229 | $0.02 | 0 min |
| search | `se1-locate-definition-fimbul` | fimbul | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 2 | 31k | 193 | $0.00 | 0 min |
| search | `se1-locate-definition-fimbul` | fimbul | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 1 | 18k | 88 | $0.03 | 0 min |
| search | `se1-locate-definition-fimbul` | fimbul | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 1 | 20k | 152 | $0.01 | 0 min |
| search | `se1-locate-definition-fimbul` | fimbul | qwen4-max | <span class="bench-pass">3/3</span> | — | 1 | 21k | 124 | $0.01 | 0 min |
| search | `se1-locate-definition-fimbul` | fimbul | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 2 | 31k | 294 | $0.00 | 0 min |
| search | `se1-locate-definition-mocca` | mocca | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 31k | 168 | $0.00 | 0 min |
| search | `se1-locate-definition-mocca` | mocca | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 31k | 167 | $0.02 | 0 min |
| search | `se1-locate-definition-mocca` | mocca | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 2 | 35k | 320 | $0.03 | 0 min |
| search | `se1-locate-definition-mocca` | mocca | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 3 | 34k | 220 | $0.00 | 0 min |
| search | `se1-locate-definition-mocca` | mocca | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 1 | 18k | 88 | $0.02 | 0 min |
| search | `se1-locate-definition-mocca` | mocca | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 1 | 20k | 158 | $0.01 | 0 min |
| search | `se1-locate-definition-mocca` | mocca | qwen4-max | <span class="bench-pass">3/3</span> | — | 1 | 21k | 92 | $0.01 | 0 min |
| search | `se1-locate-definition-mocca` | mocca | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 3 | 41k | 318 | $0.00 | 0 min |
| search | `se2-locate-example` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 47k | 307 | $0.00 | 0 min |
| search | `se2-locate-example` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 31k | 178 | $0.02 | 0 min |
| search | `se2-locate-example` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 5 | 31k | 624 | $0.03 | 0 min |
| search | `se2-locate-example` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 2 | 27k | 156 | $0.00 | 0 min |
| search | `se2-locate-example` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 1 | 18k | 89 | $0.02 | 0 min |
| search | `se2-locate-example` | general | kimi-k3.1-pro | <span class="bench-partial">2/3</span> | wrong answer | 2 | 26k | 241 | $0.01 | 0 min |
| search | `se2-locate-example` | general | qwen4-max | <span class="bench-pass">3/3</span> | — | 1 | 21k | 100 | $0.01 | 0 min |
| search | `se2-locate-example` | general | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 1 | 20k | 83 | $0.00 | 0 min |
| search | `se3-find-call-sites` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 31k | 427 | $0.00 | 0 min |
| search | `se3-find-call-sites` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 31k | 393 | $0.02 | 0 min |
| search | `se3-find-call-sites` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 8 | 41k | 1k | $0.03 | 0 min |
| search | `se3-find-call-sites` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 2 | 24k | 155 | $0.00 | 0 min |
| search | `se3-find-call-sites` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 1 | 18k | 126 | $0.03 | 0 min |
| search | `se3-find-call-sites` | general | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 1 | 20k | 271 | $0.01 | 1 min |
| search | `se3-find-call-sites` | general | qwen4-max | <span class="bench-pass">3/3</span> | — | 3 | 33k | 485 | $0.01 | 0 min |
| search | `se3-find-call-sites` | general | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 2 | 21k | 211 | $0.00 | 0 min |
| search | `se4-count-jl-files` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 47k | 442 | $0.00 | 0 min |
| search | `se4-count-jl-files` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 47k | 434 | $0.03 | 0 min |
| search | `se4-count-jl-files` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 6 | 41k | 952 | $0.03 | 0 min |
| search | `se4-count-jl-files` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 1 | 18k | 94 | $0.00 | 0 min |
| search | `se4-count-jl-files` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 2 | 28k | 163 | $0.03 | 0 min |
| search | `se4-count-jl-files` | general | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 1 | 20k | 191 | $0.01 | 0 min |
| search | `se4-count-jl-files` | general | qwen4-max | <span class="bench-pass">3/3</span> | — | 2 | 33k | 303 | $0.01 | 0 min |
| search | `se4-count-jl-files` | general | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 3 | 32k | 524 | $0.00 | 1 min |
| search | `se5-find-constant` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 31k | 287 | $0.00 | 0 min |
| search | `se5-find-constant` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 31k | 303 | $0.02 | 0 min |
| search | `se5-find-constant` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 4 | 42k | 548 | $0.03 | 0 min |
| search | `se5-find-constant` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 2 | 28k | 178 | $0.00 | 0 min |
| search | `se5-find-constant` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 1 | 18k | 123 | $0.03 | 0 min |
| search | `se5-find-constant` | general | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 1 | 23k | 281 | $0.01 | 0 min |
| search | `se5-find-constant` | general | qwen4-max | <span class="bench-pass">3/3</span> | — | 1 | 21k | 209 | $0.01 | 0 min |
| search | `se5-find-constant` | general | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 3 | 32k | 382 | $0.00 | 1 min |
| search | `se6-call-chain` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 6 | 66k | 1k | $0.00 | 0 min |
| search | `se6-call-chain` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 5 | 49k | 836 | $0.03 | 0 min |
| search | `se6-call-chain` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 9 | 44k | 1k | $0.04 | 0 min |
| search | `se6-call-chain` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 8 | 64k | 623 | $0.00 | 0 min |
| search | `se6-call-chain` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 5 | 51k | 446 | $0.03 | 0 min |
| search | `se6-call-chain` | general | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 4 | 47k | 388 | $0.01 | 0 min |
| search | `se6-call-chain` | general | qwen4-max | <span class="bench-pass">3/3</span> | — | 6 | 48k | 689 | $0.01 | 0 min |
| search | `se6-call-chain` | general | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 8 | 66k | 989 | $0.01 | 1 min |
| search | `src-battmo-locate-module` | battmo | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 31k | 368 | $0.00 | 0 min |
| search | `src-battmo-locate-module` | battmo | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 47k | 583 | $0.03 | 0 min |
| search | `src-battmo-locate-module` | battmo | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 2 | 27k | 594 | $0.03 | 0 min |
| search | `src-battmo-locate-module` | battmo | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 1 | 18k | 129 | $0.00 | 0 min |
| search | `src-battmo-locate-module` | battmo | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 1 | 18k | 73 | $0.02 | 0 min |
| search | `src-battmo-locate-module` | battmo | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 1 | 23k | 297 | $0.01 | 0 min |
| search | `src-battmo-locate-module` | battmo | qwen4-max | <span class="bench-pass">3/3</span> | — | 1 | 21k | 199 | $0.01 | 0 min |
| search | `src-battmo-locate-module` | battmo | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 1 | 20k | 220 | $0.00 | 0 min |
| search | `src-fimbul-locate-module` | fimbul | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 31k | 288 | $0.00 | 0 min |
| search | `src-fimbul-locate-module` | fimbul | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 47k | 510 | $0.03 | 0 min |
| search | `src-fimbul-locate-module` | fimbul | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 1 | 20k | 394 | $0.02 | 0 min |
| search | `src-fimbul-locate-module` | fimbul | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 1 | 18k | 97 | $0.00 | 0 min |
| search | `src-fimbul-locate-module` | fimbul | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 1 | 18k | 75 | $0.02 | 0 min |
| search | `src-fimbul-locate-module` | fimbul | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 1 | 20k | 213 | $0.01 | 0 min |
| search | `src-fimbul-locate-module` | fimbul | qwen4-max | <span class="bench-pass">3/3</span> | — | 1 | 21k | 196 | $0.01 | 0 min |
| search | `src-fimbul-locate-module` | fimbul | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 1 | 21k | 302 | $0.00 | 0 min |
| search | `src-jutuldarcy-locate-module` | jutuldarcy | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 31k | 356 | $0.00 | 0 min |
| search | `src-jutuldarcy-locate-module` | jutuldarcy | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 37k | 375 | $0.02 | 0 min |
| search | `src-jutuldarcy-locate-module` | jutuldarcy | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 1 | 24k | 536 | $0.02 | 0 min |
| search | `src-jutuldarcy-locate-module` | jutuldarcy | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 1 | 18k | 151 | $0.00 | 0 min |
| search | `src-jutuldarcy-locate-module` | jutuldarcy | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 1 | 18k | 84 | $0.02 | 0 min |
| search | `src-jutuldarcy-locate-module` | jutuldarcy | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 1 | 20k | 214 | $0.01 | 0 min |
| search | `src-jutuldarcy-locate-module` | jutuldarcy | qwen4-max | <span class="bench-pass">3/3</span> | — | 1 | 21k | 192 | $0.01 | 0 min |
| search | `src-jutuldarcy-locate-module` | jutuldarcy | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 1 | 21k | 168 | $0.00 | 0 min |
| search | `src-mocca-locate-module` | mocca | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 31k | 316 | $0.00 | 0 min |
| search | `src-mocca-locate-module` | mocca | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 41k | 425 | $0.02 | 0 min |
| search | `src-mocca-locate-module` | mocca | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 1 | 24k | 480 | $0.02 | 0 min |
| search | `src-mocca-locate-module` | mocca | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 1 | 21k | 165 | $0.00 | 0 min |
| search | `src-mocca-locate-module` | mocca | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 1 | 18k | 75 | $0.02 | 0 min |
| search | `src-mocca-locate-module` | mocca | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 1 | 23k | 226 | $0.01 | 1 min |
| search | `src-mocca-locate-module` | mocca | qwen4-max | <span class="bench-pass">3/3</span> | — | 1 | 21k | 200 | $0.01 | 0 min |
| search | `src-mocca-locate-module` | mocca | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 1 | 20k | 159 | $0.00 | 0 min |
| small | `sw1-ten-cases-to-csv` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 13 | 314k | 10k | $0.02 | 1 min |
| small | `sw1-ten-cases-to-csv` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 18 | 375k | 11k | $0.37 | 1 min |
| small | `sw1-ten-cases-to-csv` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 28 | 462k | 7k | $0.37 | 1 min |
| small | `sw1-ten-cases-to-csv` | general | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 26 | 392k | 3k | $0.02 | 1 min |
| small | `sw1-ten-cases-to-csv` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 17 | 276k | 1k | $0.23 | 1 min |
| small | `sw1-ten-cases-to-csv` | general | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 13 | 261k | 1k | $0.07 | 1 min |
| small | `sw1-ten-cases-to-csv` | general | qwen4-max | <span class="bench-pass">3/3</span> | — | 13 | 315k | 4k | $0.21 | 1 min |
| small | `sw1-ten-cases-to-csv` | general | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 14 | 302k | 4k | $0.03 | 7 min |
| usage | `use-bm-cell-capacity` | battmo | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 6 | 128k | 2k | $0.00 | 0 min |
| usage | `use-bm-cell-capacity` | battmo | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 6 | 96k | 1k | $0.05 | 0 min |
| usage | `use-bm-cell-capacity` | battmo | gemini-4-hydrogen | <span class="bench-fail">0/3</span> | hit budget | 0 | 825k | 7k | $0.24 | 2 min |
| usage | `use-bm-cell-capacity` | battmo | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 6 | 67k | 473 | $0.00 | 0 min |
| usage | `use-bm-cell-capacity` | battmo | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 8 | 95k | 532 | $0.05 | 1 min |
| usage | `use-bm-cell-capacity` | battmo | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 6 | 74k | 813 | $0.02 | 1 min |
| usage | `use-bm-cell-capacity` | battmo | qwen4-max | <span class="bench-pass">3/3</span> | — | 9 | 114k | 1k | $0.03 | 1 min |
| usage | `use-bm-cell-capacity` | battmo | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 7 | 83k | 2k | $0.01 | 1 min |
| usage | `use-csv-mean` | general | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 47k | 315 | $0.00 | 0 min |
| usage | `use-csv-mean` | general | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 41k | 307 | $0.02 | 0 min |
| usage | `use-csv-mean` | general | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 2 | 32k | 607 | $0.03 | 0 min |
| usage | `use-csv-mean` | general | gpt-6-luna | <span class="bench-partial">2/3</span> | wrong answer | 3 | 37k | 280 | $0.00 | 0 min |
| usage | `use-csv-mean` | general | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 1 | 18k | 137 | $0.03 | 0 min |
| usage | `use-csv-mean` | general | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 2 | 34k | 357 | $0.01 | 0 min |
| usage | `use-csv-mean` | general | qwen4-max | <span class="bench-pass">3/3</span> | — | 1 | 25k | 302 | $0.01 | 0 min |
| usage | `use-csv-mean` | general | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 3 | 43k | 493 | $0.00 | 1 min |
| usage | `use-jd-well-api` | jutuldarcy | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 3 | 55k | 712 | $0.00 | 0 min |
| usage | `use-jd-well-api` | jutuldarcy | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 2 | 48k | 637 | $0.03 | 0 min |
| usage | `use-jd-well-api` | jutuldarcy | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 3 | 38k | 736 | $0.03 | 0 min |
| usage | `use-jd-well-api` | jutuldarcy | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 2 | 25k | 148 | $0.00 | 0 min |
| usage | `use-jd-well-api` | jutuldarcy | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 2 | 29k | 211 | $0.03 | 0 min |
| usage | `use-jd-well-api` | jutuldarcy | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 2 | 36k | 439 | $0.01 | 0 min |
| usage | `use-jd-well-api` | jutuldarcy | qwen4-max | <span class="bench-pass">3/3</span> | — | 2 | 33k | 459 | $0.01 | 0 min |
| usage | `use-jd-well-api` | jutuldarcy | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 3 | 43k | 697 | $0.00 | 1 min |
| usage | `use-mc-list-examples` | mocca | claude-haiku-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 31k | 237 | $0.00 | 0 min |
| usage | `use-mc-list-examples` | mocca | claude-sonnet-5-5 | <span class="bench-pass">3/3</span> | — | 1 | 31k | 232 | $0.02 | 0 min |
| usage | `use-mc-list-examples` | mocca | gemini-4-hydrogen | <span class="bench-pass">3/3</span> | — | 2 | 24k | 444 | $0.02 | 0 min |
| usage | `use-mc-list-examples` | mocca | gpt-6-luna | <span class="bench-pass">3/3</span> | — | 1 | 18k | 114 | $0.00 | 0 min |
| usage | `use-mc-list-examples` | mocca | gpt-6.2-sol | <span class="bench-pass">3/3</span> | — | 1 | 18k | 121 | $0.03 | 0 min |
| usage | `use-mc-list-examples` | mocca | kimi-k3.1-pro | <span class="bench-pass">3/3</span> | — | 1 | 20k | 259 | $0.01 | 0 min |
| usage | `use-mc-list-examples` | mocca | qwen4-max | <span class="bench-pass">3/3</span> | — | 1 | 21k | 198 | $0.01 | 0 min |
| usage | `use-mc-list-examples` | mocca | qwen3.8:27b | <span class="bench-pass">1/1</span> | — | 2 | 31k | 347 | $0.00 | 1 min |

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
