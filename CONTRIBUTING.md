# Contributing

Small changes, checked by one command. Run it before you push.

## Setup

Needs [uv](https://docs.astral.sh/uv/). No containers, keys or models for the checks below.

```sh
git clone https://github.com/iamashraf/fs-voice-agent && cd fs-voice-agent
make verify
```

`make verify` runs ruff (lint and format), `mypy --strict`, the size check, the tests and the offline eval. CI runs the same target.

## Code layout

Limits, enforced by ruff and `tools/check_size.py`:

| Limit | Value |
|---|---|
| Module length | 500 lines (build fails above) |
| Function length | 60 lines flagged, aim for 40 |
| McCabe complexity | 10 |
| Arguments per function | 5 |
| Statements per function | 50 |

Split a function that breaks a limit into helpers. If splitting would only spread shared state or rename parameters, add `# noqa: <CODE>  reason` on that line with a real reason.

One module is waived: `src/fsva/session/session.py` is a single-actor state machine. Its cap is its current size in `WAIVERS` in `tools/check_size.py`. It must not grow.

## Comments

A comment says why, in one line, when the code cannot show it. Do not restate what the code does, do not record history ("changed from", "used to") and do not excuse a shortcut. Delete commented-out code: `ruff` rejects it (rule `ERA001`). A comment that restates or records history cannot be checked without false positives, so review catches it.

## Extension points

Add a provider or transport by implementing a Protocol. Do not edit the session.

- `CallAudio`, `CallControl`: the call transport (`src/fsva/transport/base.py`)
- `ReplyEngine`: how a reply is produced (`src/fsva/replies/base.py`)
- `SpeechToText`, `LanguageModel`, `TextToSpeech`: providers (`src/fsva/providers/base.py`)
- `Vad`, `EndOfTurn`: turn taking (`src/fsva/turn/`)
