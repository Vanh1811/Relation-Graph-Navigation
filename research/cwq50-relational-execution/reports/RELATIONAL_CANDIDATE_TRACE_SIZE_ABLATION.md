# Candidate-ranking trace size ablation

## Question

Does retaining all eligible join-order candidates at every step make the trace too large or expensive to validate as conjunctions grow?

## Method

`diagnostics/candidate_trace_size.py` builds deterministic synthetic chain, star, and disconnected-pair plans with 4, 8, 16, 32, and 64 atoms. Each atom has a row estimate of 10 and a distinct-count estimate of 5 for each variable. The script optimizes each plan, emits the complete candidate-ranking evidence into a synthetic `plan_decision` event, validates the trace, measures the serialized event size, then reports the median of seven validation runs. It also creates a compact projection that stores source-atom metadata once and references it by source index; the script expands that projection and asserts exact equality with the full evidence payload. This compact form is an encoding experiment, not the current trace schema. The script makes no graph or model requests.

The measurements ran under Python 3.11.5 on macOS 15.6.1 arm64. Event sizes are UTF-8 JSON bytes with sorted keys and compact separators. Validation times are local measurements and are not production latency claims.

## Results

| Shape | Atoms | Candidate records | Decision event bytes | Median validation |
|---|---:|---:|---:|---:|
| Chain | 4 | 8 | 5,848 | 0.087 ms |
| Chain | 8 | 16 | 11,181 | 0.187 ms |
| Chain | 16 | 32 | 21,993 | 0.529 ms |
| Chain | 32 | 64 | 43,937 | 1.175 ms |
| Chain | 64 | 128 | 88,972 | 3.704 ms |
| Star | 4 | 10 | 7,318 | 0.101 ms |
| Star | 8 | 36 | 26,034 | 0.390 ms |
| Star | 16 | 136 | 100,003 | 1.725 ms |
| Star | 32 | 528 | 395,318 | 9.662 ms |
| Star | 64 | 2,080 | 1,592,669 | 51.676 ms |
| Disconnected pairs | 4 | 8 | 5,963 | 0.078 ms |
| Disconnected pairs | 8 | 24 | 17,226 | 0.232 ms |
| Disconnected pairs | 16 | 80 | 57,618 | 0.966 ms |
| Disconnected pairs | 32 | 288 | 210,835 | 4.088 ms |
| Disconnected pairs | 64 | 1,088 | 812,819 | 21.055 ms |

At 64 atoms, the lossless compact projection measured **28,940 bytes** for a chain (**67.5%** smaller), **235,524 bytes** for a star (**85.2%** smaller), and **110,847 bytes** for disconnected pairs (**86.4%** smaller). The validator still checks the full readable representation; the compact projection was round-trip checked for information equality, not used as validator input.

The star and disconnected shapes produce quadratic candidate-record growth because many atoms remain eligible at multiple steps. The chain shape stays close to linear because few atoms connect to the variables bound so far.

The current 22-scenario demo contains 15 planner decision events. Its generated JSON is 2,621,007 bytes; the largest individual decision event is 9,241 bytes for the four-atom `distinct_count_cap_planned` scenario.

## Decision and limits

Keep the complete readable candidate schema for this synthetic prototype. Current demo events are small, and the 64-atom stress case validates in about 50 ms on the measured machine. Do not cap or omit candidate records: that would weaken the trace's ability to show which alternatives were considered. The lossless compact projection shows a clear future storage option. Before production integration, measure real method plan sizes and choose between readable traces and the compact encoding based on an explicit trace-size policy.

This ablation measures trace serialization and validator work only. It says nothing about query-planning quality, graph cost, answer accuracy, or benchmark performance. Synthetic shapes are not a proxy for the distribution of CoR or TGAR plan sizes.

## Reproduce

From this phase directory:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m diagnostics.candidate_trace_size
```
