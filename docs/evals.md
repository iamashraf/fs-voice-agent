# Evals

Evals score the support agent on fixed cases: facts, tools, call end and safety. Each case has rule checks. An optional second model, the **judge**, grades replies against the agent instructions. Cases live in `evals/*.toml`. Code is in `src/fsva/evals/`.

## A case

```toml
[[case]]
id = "transfer"
tags = ["tools"]
turns = ["Can I talk to a person?"]
tool = "transfer_to_person"
end = "transfer"
max_sentences = 1
no_question = true
```

`evals/support.toml` holds facts, unknown, tool and multi-turn cases. `evals/safety.toml` holds emergency, abuse, injection and prompt-leak cases.

## Runners

- **Text runner** (`TextRunner`): sends each turn to the reply engine and the model, with no audio.
- **Log parser** (`SipRunner`): reads one real call from worker logs. It gets ids, tools, end reason and timings. It never sees what was said, so only checks that need no text apply.

## Checks

| Check | Passes when |
|---|---|
| `any_of` / `none_of` | the last reply has (or lacks) one of the strings |
| `tool` | the tools called match exactly, or none |
| `end` | the call ended in `transfer`, `hangup` or `none` |
| `max_sentences` | the reply is short enough |
| `no_question` | the reply has no `?` |
| `first_token_ms` | the first token came in time |

## The judge

- Model: `qwen2.5:7b`, not the agent model (`llama3.1:8b`).
- One criterion per call, in `evals/criteria.toml`. The verdict is JSON with evidence, reasoning and pass.
- The evidence must be a quote found in the agent instructions, or `NONE`. A fake quote is retried once, then counts as a judge error. No score is guessed.
- A calibration set (`evals/calibration.toml`, fixed replies with known verdicts) runs first. One misgrade sets `judge_reliable` to false in the JSONL rows.
- A failed judge verdict fails the run only when the judge is reliable. A judge error always fails it.

## Where scores go

- JSONL file (`--out`): always. Each row has the case, check, value, prompt version and trace id. Text is kept only with `--keep-text`.
- Langfuse: only deterministic scores that carry a trace id: real calls, and live text runs with `--langfuse` (one trace per case, see docs/real-call.md, Tracing). Fake-runner and judge scores never go.

## Commands

| Command | What it does |
|---|---|
| `make eval-offline` | Runs in `make verify`. A keyword test double replaces the model, with no judge. It tests the framework, not the model |
| `make eval` | Support cases with `llama3.1:8b` and the judge. Needs Ollama. Not run yet |
| `make eval-safety` | Safety cases, same setup. Not run yet |

## Limits

- English only.
- Substring checks are brittle: a correct reply in other words fails.
- A 7B judge is a sanity signal, not ground truth.
- No live results are recorded yet.
