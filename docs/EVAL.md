# Evaluation Report (`docs/EVAL.md`)

> **Current Status:** Live Ollama evaluation has **not yet been executed** on this machine because `ollama` is not installed and Docker Desktop is not currently running. Per project integrity rules, no fabricated metrics are committed here.

## How to Generate Real Numbers (`E3`)

Once Docker and Ollama (`qwen2.5:1.5b`, `qwen2.5:3b`, `nomic-embed-text`) are running:

```bash
make up
make migrate
make seed
make eval RUNS=5
```

Running `make eval RUNS=5` executes `relay eval --runs 5` over `data/golden.jsonl` (`temperature=0`, `seed=7`), writes `eval/runs/run_1.jsonl` through `eval/runs/run_5.jsonl`, and automatically overwrites this file (`docs/EVAL.md`) with:
- Mean action accuracy
- Mean category accuracy
- Prompt-injection recall and false positives
- Action stability across all 5 runs (`%` of tickets with identical action in every run)
- Total tokens in/out and wall time per run
- Per-ticket error table (`Expected` vs `Actual`)
