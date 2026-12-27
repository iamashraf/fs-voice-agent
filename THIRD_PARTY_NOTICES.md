# Third-party notices

fs-voice-agent is Apache-2.0 (see `LICENSE`). This file lists the third-party code, models and tools the repo includes, builds from or fetches. The repo ships no binaries and no models. Two files in it are third-party code: a patch under MPL-1.1 and a minified JsSIP bundle under MIT.

If you publish a container image built from this repo, you take on the licences of what is inside it. That includes source-offer terms for LGPL and GPL parts (sofia-sip, spandsp, and the espeak-ng libraries in the `local` image).

## How licences were checked

| Mark | Meaning |
|---|---|
| Source | Read from the upstream licence file at the pinned commit or tag, or from the model card, on 2026-12-24 |
| Package | Read from installed package metadata (`importlib.metadata` on the `uv.lock` versions, all extras) |
| Not verified | Not read from a live source. Treat as unknown |

## Included in this repo

| Item | Version | Use | Licence | Checked |
|---|---|---|---|---|
| `freeswitch/patches/freeswitch-3248.patch` | FreeSWITCH commit c13adcc48c13477680091a1cb235fe694e03dc31 (PR 3248, not merged upstream), by mirceabh | Not applied by default; the base has an optional `fs-base-3248` target (its own copy at `freeswitch/base/patches/3248.patch`) | MPL-1.1. The patched file states "Version: MPL 1.1". Text in `licences/MPL-1.1.txt` | Source (file header; FreeSWITCH `debian/copyright` lists MPL-1.1) |
| `web/jssip.min.js` | JsSIP 3.15.1 with debug 4.4.3, ms 2.1.3, events 3.3.0, sdp-transform 3.0.0, from npm (jssip tarball sha512 integrity matched the registry). Bundled with `esbuild 0.28.2 --bundle --minify --format=iife` from `window.JsSIP = require("jssip")`. sha256 776b00008c3f5363ead213c4c6f5fa83dcdca1729bfd700f4ef4fd55d9ab06b3 | SIP over WebSocket for the browser page `web/index.html` | All MIT. Texts in `licences/jssip-bundle.txt` | Package (each `package.json` licence field and licence file in the npm tarballs, 2026-12-25) |
| `tests/fixtures/speech_8k.raw` | n/a | Test input for the VAD | 5.75 s cut from "The Memoirs of Sherlock Holmes" (Arthur Conan Doyle), chapter 1, LibriVox recording, converted to 8 kHz 16-bit mono. LibriVox recordings are public domain; the archive.org item metadata carries the Public Domain Mark 1.0 (`creativecommons.org/publicdomain/mark/1.0/`). Origin: `archive.org/details/memoirs_sherlock_holmes_1007_librivox`, file `memoirs_01_doyle_64kb.mp3` | Source (archive.org item metadata) |
| `tests/fixtures/silero_ref.json` | n/a | Reference VAD probabilities | Generated with Silero VAD 5.1.2 (MIT) from the fixture above | Source |

## Fetched by image builds

| Item | Version | Use | Licence | Checked |
|---|---|---|---|---|
| python (Docker official image) | 3.12.16-slim-bookworm, digest pinned | App image base | Python: PSF. Debian 12.15 packages inside, each under its own licence (see note below). No apt install in `Containerfile`, so the final image holds only the base packages | Source (`/usr/share/doc/*/copyright` in the pinned image) |
| uv (image) | 0.13.5, digest pinned | Build stage only, not in final image | MIT or Apache-2.0 (MIT file read) | Source |
| debian | 12-slim (bookworm), digest pinned | FreeSWITCH image base and runtime | Each package under its own licence (see note below) | Source (`/usr/share/doc/*/copyright`) |
| Kamailio | 6.0.1-1+deb13u2 (Debian trixie package `kamailio`, installed by `kamailio/Containerfile`) | SIP front for the optional `kamailio` compose profile, in its own container | GPL-2.0-or-later (Debian copyright file: `License: GPL-2.0+` for `Files: *`, with some BSD, ISC, MIT and OpenSSL files) | Source (`/usr/share/doc/kamailio/copyright` read inside the built image, `dpkg -s kamailio` for the version) |
| FreeSWITCH | v1.11.5 (4bd5e808), shared base `freeswitch/base` | Built from source | MPL-1.1 | Source |
| mod_earshot | d1f274832abc77b699171c2b237c9fdb786e8682 | Built from source | MIT | Source (`LICENSE` and `NOTICE` at that commit) |
| libwebsockets | v4.5.8 (fbb0baf6) | Built from source | MIT, with some BSD, zlib and CC0 files | Source |
| sofia-sip | 32d723dd (v1.13.20) | Built from source | LGPL-2.1 | Source |
| spandsp | 8a1ca582 (v3.1.2) | Built from source | LGPL-2.1 for the library. Test suite and some support code GPL-2 | Source |
| Debian dev and runtime libs (OpenSSL, libcurl, libopus, libsndfile, libspeex, libsqlite3, libtiff, liblua5.3, libpcre2 and others in `freeswitch/base/Containerfile` and `freeswitch/Containerfile`) | bookworm | Linked into FreeSWITCH | OpenSSL 3 (libssl3t64): Apache-2.0. libcurl4t64: curl licence. libopus0: BSD-2-Clause and BSD-3-Clause. libsndfile1: LGPL-2.1+ (library), GPL-2+ and GPL-3+ for tools and tests. libpcre2-8-0: BSD-3-Clause, with BSD-2-Clause, X11 and public domain files. zlib1g: Zlib. libsqlite3-0: public domain (plus one GPL-2+ file). libspeex1, libspeexdsp1: BSD-3-Clause. libtiff6: Hylafax (permissive). liblua5.3-0: Expat (MIT). libedit2, libminiupnpc18, libnatpmp1t64: BSD-3-Clause. libjpeg62-turbo: Zlib, BSD-3-Clause and IJG-style. ca-certificates: MPL-2.0 and GPL-2+ | Source (copyright files, installed in a temporary `debian:trixie-slim` container) |

## Python runtime dependencies

Direct dependencies from `pyproject.toml`, then notable transitive ones. The full list is in `uv.lock`.

| Item | Version | Use | Licence | Checked |
|---|---|---|---|---|
| aiohttp | 3.14.5 | HTTP and WebSocket | Apache-2.0 AND MIT | Package |
| numpy | 2.5.5 | Audio arrays | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | Package |
| onnxruntime | 1.32.0 | Silero VAD, Kokoro | MIT | Package |
| faster-whisper (extra `local`) | 1.2.1 | Speech to text | MIT | Package |
| ctranslate2 (via faster-whisper) | 4.9.5 | Whisper inference | MIT | Package |
| av (via faster-whisper) | 19.1.0 | Audio decode | PyAV is BSD-3-Clause. The manylinux x86_64 wheel bundles FFmpeg shared libs (`libavcodec`, `libavformat`, `libswscale` and others) built with `--enable-version3` (`libavcodec` reports "LGPL version 3 or later"). It also bundles `libx264` and `libx265`, `libvpx`, `libopus`, `libgnutls`, `libdav1d` and `libSvtAv1Enc`. The wheel ships only the PyAV licence, no FFmpeg or codec licence texts. x264 and x265 are GPL-2+ upstream | Package, wheel contents read. Bundled lib licence texts Not verified |
| kokoro-onnx (extra `local`) | 0.6.1 | Text to speech | MIT (metadata empty; LICENSE read on GitHub default branch) | Source |
| phonemizer (via kokoro-onnx) | 3.6.0 | Text to phonemes | GPL-3.0-or-later | Package |
| espeakng-loader (via kokoro-onnx) | 0.2.4 | Loads bundled espeak-ng | MIT (metadata empty; LICENSE read on default branch). Bundles espeak-ng, GPL-3.0 | Source |
| langgraph (extra `langgraph`) | 1.3.6 | Optional reply engine | MIT | Package |
| langchain-core, langgraph-checkpoint, -prebuilt, -sdk, langsmith | 1.9.6, 4.4.2, 1.2.0, 0.4.17, 0.18.3 | langgraph dependencies | MIT | Package |
| websockets (via langgraph-sdk) | 17.4 | Transitive | BSD-3-Clause | Package |
| certifi | 2026.11.20 | TLS roots | MPL-2.0 | Package |
| tqdm | 4.70.2 | Progress bars | MPL-2.0 AND MIT | Package |
| huggingface_hub | 2.8.0 | Model download | Apache-2.0 | Package |

Other transitive packages report MIT, BSD, Apache-2.0, PSF-2.0 or dual forms. None reported GPL, LGPL or AGPL except phonemizer. No package reported an unknown licence except kokoro-onnx and espeakng-loader, handled above.

## Models

The repo ships none. The first three are fetched or supplied by you at run time.

| Item | Version | Use | Licence | Checked |
|---|---|---|---|---|
| Silero VAD | v5.1.2, sha256 pinned in `scripts/fetch_models.sh` | Voice activity detection | MIT | Source (LICENSE at tag) |
| Whisper base.en via Systran/faster-whisper-base.en | HF revision 3d3d5dee | Speech to text | Original OpenAI Whisper code and weights: MIT (`LICENSE` in github.com/openai/whisper, "MIT License"). The Systran conversion card says MIT. The openai/whisper-base.en card says Apache-2.0, which conflicts with the Whisper repo. Treat as MIT | Source (repo LICENSE, both cards via the HF API) |
| Kokoro-82M | HF revision f3ff3571 | Text to speech weights | Apache-2.0 (card). `kokoro-v1.0.onnx` (f32) comes from taylorchu/kokoro-onnx v0.2.0 (MIT repo). `voices-v1.0.bin` holds the style vectors. Both are on the `model-files-v1.0` release of thewh1teagle/kokoro-onnx, whose README says "kokoro model: Apache 2.0". The release page has no licence file of its own | Source (card, release notes, README). No separate licence file for the conversions |
| Ollama with llama3.1:8b (default) or llama3.2 | Ollama registry, you pull it | Optional LLM on the host | Llama 3.1 Community Licence for llama3.1:8b (read with `ollama show llama3.1:8b --license`). Llama 3.2 Community Licence for llama3.2. Ollama itself: MIT | Source |

## Dev and CI tools

Not shipped. Used to test and lint.

| Item | Version | Use | Licence | Checked |
|---|---|---|---|---|
| pytest, pytest-asyncio | 9.2.0, 1.5.0 | Tests | MIT, Apache-2.0 | Package |
| ruff, mypy | 0.17.8, 2.5.0 | Lint, types | MIT | Package |
| hadolint | not pinned | Named in `Containerfile` comments only; CI does not run it | GPL-3.0 | Source |
| zizmor, zizmorcore/zizmor-action | v0.9.2 | Workflow lint | MIT | Source |
| step-security/harden-runner | v2.24.1 | CI runner hardening | Apache-2.0 | Source |
| actions/checkout | v7.0.1 | CI | MIT | Source |
| astral-sh/setup-uv | v10.4.2 | CI | MIT | Source |

## Licence notes

- **MPL-1.1 (patch, FreeSWITCH):** file-level copyleft. The patch stays under MPL-1.1 with its header. If you ship a patched FreeSWITCH, you must make the patched source available. `licences/MPL-1.1.txt` is the full text.
- **LGPL-2.1 (sofia-sip, spandsp):** linked into FreeSWITCH in the image. Distributing the image means providing the corresponding source and allowing relinking. Parts of spandsp are GPL-2.
- **GPL-2.0-or-later (Kamailio):** runs in its own container and talks to FreeSWITCH over SIP only. Nothing here links it. Distributing the `fsva-kamailio` image means offering its source, which Debian provides.
- **GPL-3.0 (phonemizer, espeak-ng):** `kokoro_onnx/tokenizer.py` imports `phonemizer`, `espeakng_loader` and uses espeak-ng at start, so they are reachable whenever the Kokoro provider runs. They are installed by `uv sync --extra local`, so the `fsva-app-local` image contains them. The default `fsva-app` image does not. This repo ships none of that code. Distributing a `local` image carries GPL-3.0 terms for those parts.
- **MPL-2.0 (certifi, tqdm):** file-level copyleft, used unmodified.
- **Debian base packages:** each carries its own licence in `/usr/share/doc/<package>/copyright`. The final `fsva-app` images (bookworm) also contain GPL and LGPL parts such as bash, coreutils, libreadline8 (GPL-3), libgdbm6 (GPL), libgnutls30 (LGPL) and libgmp10. Publishing an image means offering their source, which Debian provides.
- **av wheel (local image only):** `faster-whisper` pulls `av`, so `fsva-app-local` ships FFmpeg libs plus x264 and x265. x264 and x265 are GPL-2+ upstream, so the FFmpeg "LGPL" label may not cover the whole wheel. Redistributing that image needs the source for those libs. Not resolved here.
