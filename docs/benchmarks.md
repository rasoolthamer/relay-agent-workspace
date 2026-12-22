# Measured worker performance

Windows, Python 3.13, temporary SQLite WAL database, one in-process worker, deterministic demo adapter, local disk. Command from backend

```sh
python evaluate.py --repeat 20
```

Six cases repeated 20 times produced 120/120 matching outcomes and tool trajectories. The suite includes expected rejection and waiting states. Nearest-rank timing of Worker.tick, measured with perf_counter, includes claim, authorization, context, deterministic decisions, tool execution and persisted outcome. Enqueue, initial setup, UI, networking and real model generation are excluded.

| Quantile | Wall time |
|---|---:|
| p50 | 15.91 ms |
| p95 | 46.37 ms |
| p99 | 54.58 ms |

The six cases cover inbox digest, matching and empty searches, memory recall, deliberate tool failure and approval pause. Twelve non-demo cases are reported separately by the script. Some are covered by component tests. There is no measured production throughput, external-provider latency distribution, cross-model quality comparison or statistical grounding score. These timings cannot establish a deployment SLO.
