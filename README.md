# FrameLedger

[![CI](https://github.com/gedouluhui/frameledger/actions/workflows/ci.yml/badge.svg)](https://github.com/gedouluhui/frameledger/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/tag/gedouluhui/frameledger?label=release&sort=semver)](https://github.com/gedouluhui/frameledger/releases)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue)](https://github.com/gedouluhui/frameledger/blob/main/pyproject.toml)
[![License](https://img.shields.io/github/license/gedouluhui/frameledger)](LICENSE)
[![OpenSSF Scorecard](https://api.securityscorecards.dev/projects/github.com/gedouluhui/frameledger/badge)](https://securityscorecards.dev/viewer/?uri=github.com/gedouluhui/frameledger)

**A timestamp is a claim. Keep the frame evidence.**

![Recorded terminal session](docs/assets/demo.svg)

*Recorded output from `frameledger demo` and two `frameledger audit` runs: the demo builds a real variable-frame-rate video and runs a positive and a tampered control, then the same audit passes on the honest manifest and fails on the tampered one. Paths shortened; every other character is the recorded output. Raw transcript: [docs/assets/demo.txt](docs/assets/demo.txt).*

[Interactive demo](https://gedouluhui.github.io/frameledger/) · [Tampered example](https://gedouluhui.github.io/frameledger/tampered.html) · [中文](README.zh-CN.md) · [Offline example](docs/index.html) · [MIT license](LICENSE)

FrameLedger exports frames from a local video using an explicit sampling policy, then **decodes the source again** to audit the saved manifest and PNGs. It is designed for reproducible video-language-model data preparation—not faster decoding, video editing, or model evaluation.

Average FPS is not a frame-time oracle. Variable frame rates, nonzero start timestamps and ambiguous selection rules can make the image associated with “0.14 seconds” different from the one you intended.

## Try the real demo

Python 3.11 or newer:

```sh
git clone https://github.com/gedouluhui/frameledger.git
cd frameledger
python -m pip install .
frameledger demo --out demo-output
```

Open `demo-output/index.html`. The command encodes a self-authored, variable-frame-rate FFV1 video with visible frame numbers, samples it, and runs two fresh audits:

- `demo-output/valid/index.html`: the original sampling contract passes.
- `demo-output/tampered/index.html`: a deliberately changed PTS is detected.

The original video, PNGs and both manifests remain inspectable. No footage, weights or model APIs are downloaded. The committed HTML examples are real generated reports; download and open them for an installation-free view.

## Sample, then independently re-decode

```sh
frameledger sample video.mkv --times 0,0.14,0.16 --policy nearest --origin first-frame --out samples
frameledger audit video.mkv samples/manifest.json --out verification
```

Output includes `manifest.json`, lossless RGB PNGs, a machine-readable report and a standalone HTML timeline. Sampling is labeled **exported, not yet audited**. Sampling first streams the complete canonical index to select exact frames, then re-decodes the source to retain only selected records/pixels. An audit likewise re-decodes the full index and then performs a fresh selected-record pass before checking the saved manifest and PNGs; no PASS is based on a saved index alone.

### Declare the time contract

| Option | Meaning |
|---|---|
| `--origin first-frame` | Requests are relative to the first observed decoded-frame PTS |
| `--origin media` | Requests use the raw media presentation-time coordinate |
| `--policy nearest` | Choose the nearest observed PTS; exact ties select the earlier frame |
| `--policy previous` | Choose the last observed PTS not after the request |
| `--stream N` | Select the absolute video-stream index, not its position among video streams |
| `--max-frames N` | Stop before decoding more than `N` frames (default `250000`) |
| `--max-seconds S` | Cooperative deadline for the whole sample/audit operation, including both decode passes and evidence checks (default `120`) |
| `--max-pixels N` | Maximum decoded pixels per frame (default `16777216`) |

Decimal and rational request strings are evaluated exactly. No `index / FPS` approximation enters selection. The request domain is the closed interval from the first to the last observed PTS—not a guessed final frame duration. `previous` is not a general guarantee about a player's displayed frame, especially across gaps.

Repeated requests may select the same frame. Distinct PTS values with identical pixels remain distinct source-frame identities.

### Audit evidence

The manifest records source SHA256/name/stream, software versions, full-index digest, exact requests, selected frame index, integer PTS, rational timebase, RGB pixel digest and PNG byte digest.

The audit compares claims against fresh observations and real PNG pixels. Reports keep **declared metadata, observed source-frame facts and exported-PNG evidence separate**. A mismatched PNG is never presented as a verified source frame. Hashes establish consistency, not authenticity or a digital signature.

| Exit | Meaning |
|---|---|
| `0` | Successful export, complete matching audit, or batch with every item passing |
| `1` | Complete audit/batch found a mismatch, with no incomplete or invalid batch item |
| `2` | Invalid input or incomplete/incomparable verification |

A time/pixel budget stop produces an `incomplete` report with no verified samples. Sampling publishes only the incomplete report and HTML—never a manifest or partial PNG evidence. Audit keeps the declared metadata separate from observed facts. Limits must be positive; time must be finite and at most `86400` seconds. The time limit is checked cooperatively between frames and around evidence checks, so it cannot interrupt a stuck native decoder or file read. A tool/decoder version difference makes pixel equivalence incomparable, but a wrong pixel-format/orientation claim is a confirmed mismatch regardless of version, and confirmed failures are never downgraded by version ambiguity. Source basename is part of the explicit contract: renaming an otherwise identical source is reported separately from byte identity.

### Bounded dataset batches

`batch` audits a dataset manifest serially, with the same positive `--max-frames`, `--max-seconds` and `--max-pixels` limits applied to each item. The time limit is per item, not a deadline for the entire dataset. Relative video and sample-manifest paths resolve from the dataset manifest's directory; ordinary absolute local paths are also accepted. Network/UNC paths and symlink/reparse traversal remain unsupported.

Use a schema-1 JSON object, a JSON array, JSONL, or NDJSON. Each item has exactly two string fields:

```json
{
  "schema_version": 1,
  "items": [
    {"video": "videos/a.mkv", "manifest": "samples/a/manifest.json"},
    {"video": "videos/b.mkv", "manifest": "samples/b/manifest.json"}
  ]
}
```

```sh
frameledger batch dataset.json --max-seconds 30 --max-pixels 4194304 --out dataset-audit
```

The equivalent JSONL/NDJSON form is one `{"video":"...","manifest":"..."}` object per line (use a `.jsonl` or `.ndjson` suffix). Dataset entries are limited to 1 MiB each and paths to 4096 characters. The reader and aggregate writer stream entries instead of retaining the dataset list; only counts and the current item/report are retained.

`dataset-audit/aggregate.json` contains deterministic `summary` counts, status, budgets and an `items` array in manifest order. `generated_at` is the only intentionally variable field across identical reruns. Every completed item also has `items/item-000001/report.json` and `index.html`. Findings include a `location` with the 1-based `item`, relative report path and, when applicable, the 0-based `sample`. Invalid item inputs are isolated as `error` entries with their dataset item/manifest location; malformed dataset structure or an output write failure aborts the transaction without publishing a partial batch.

Batch status is `incomplete` if any item is incomplete or invalid, otherwise `fail` if any complete item mismatches, otherwise `pass`. This preserves fail-closed precedence while retaining passing and mismatching item evidence for inspection.

### Resumable fleets and the offline dashboard

Default batch publication remains all-or-nothing: the output directory must be new, and a malformed dataset or write failure publishes no partial batch. For long fleets, opt in to per-item checkpoints:

```sh
frameledger batch dataset.json --max-seconds 30 --out dataset-audit --resume
# After an interruption, rerun the same command with the same --out directory.
```

Resume mode atomically replaces `resume.json` after every completed item. A saved item is reused only when its 1-based entry position, declared video/sample paths, source-video SHA256, sample-manifest and exported-PNG evidence hashes, decoder fingerprint, tool version, budgets, and report-artifact hashes all still match. Unchanged completed items are skipped; changed inputs, changed budgets/decoder, missing files, or corrupt reports/checkpoint data are rerun. Input-error entries are retained for display but are not treated as reusable completed evidence. An interrupted checkpoint and its aggregate/dashboard remain `incomplete`, never `pass`; rerun with `--resume` to continue. Existing outputs without a FrameLedger resume checkpoint are rejected rather than overwritten; a corrupt checkpoint is safely rebuilt.

Every batch also writes a self-contained root `index.html` fleet dashboard. It works offline with embedded CSS/JavaScript and no network dependencies, shows status counts, supports text/status/finding-code filters, links each item (`#item-000001`) to its JSON and HTML reports, displays located finding codes, and paginates statically at 50 items per page. The regression suite exercises a 1,000-item fleet.

## What this version does not prove

- The original recording was complete. FrameLedger observes the supplied file and refuses reported FFmpeg errors, including demuxer truncation errors; a self-consistent shortened/re-encoded file has no knowable missing history.
- That a frame selection is useful for a VLM, a benchmark is unbiased, or model predictions are correct.
- Audio synchronization, HDR/colorimetric fidelity, rotation-aware presentation, GPU behavior or browser-accurate seeking. Output is **CPU RGB24 in raw decoded orientation**.
- Cross-version decoder equality. Use the recorded tool/PyAV/FFmpeg versions to reproduce exact evidence.

Only ordinary local media is supported. UNC paths, mapped remote drives, symlinks/reparse traversal and nested media I/O are rejected. Container/protocol allowlists exclude playlist/concat/sequence workflows. These checks are **not an OS security sandbox**: use up-to-date decoders and do not treat this package as a way to safely execute arbitrary hostile codec inputs.

Defaults: 8 GiB source bytes, 250,000 decoded frames, 16,777,216 pixels/frame, 128 samples, 16 MiB sample manifest, 64 MiB/PNG, 1 MiB/dataset entry. The 120-second deadline covers one sample/audit operation (or one batch item), including both decode passes and evidence checks; it is checked cooperatively between frames and cannot interrupt a stuck native decoder or file read. Full sequential decoding favors evidence over speed.

FrameLedger temporarily enables per-thread FFmpeg error capture and disables repeated-message suppression, restoring the previous logging settings afterward. Its scans are serialized in-process; do not run it concurrently with unrelated PyAV operations that change global logging. Use separate processes for parallel jobs.

`scan_video()` hashes the exact schema-1 canonical JSON array incrementally—`[` + comma-separated `json.dumps(row, sort_keys=True, separators=(',', ':'))` + `]`—without retaining the frame list. The default result contains `frame_count` and `index_sha256` but no `frames` key. This preserves existing index hashes while keeping scan metadata memory bounded by the current frame and any explicitly retained selections (at most 128 requests). Pass `include_frames=True` only for deliberate small, trusted inspections that need every legacy row; normal sampling and audit paths do not use it.

Input files are read-only; output directories must be new. Sample, demo, report and batch publication share one OS-backed per-destination guard in a fixed per-user cache. The guard is released automatically on process exit; the next cooperating writer removes stale staging and verified empty legacy locks before starting. POSIX publication atomically reserves the destination name before rename, so a concurrently created empty directory cannot be replaced. Bounded transient `PermissionError` retries remain. This is not hostile-filesystem or power-loss atomicity. Reports contain video thumbnails and filenames: review your own report before sharing. There is no telemetry or runtime upload.

## Python API

```python
from frameledger.manifest import sample_video
from frameledger.audit import audit_manifest
from frameledger.batch import audit_dataset
from frameledger.decode import scan_video

sample_video("video.mkv", ["0", "0.14"], "samples", policy="nearest", origin="first-frame",
             max_seconds=120, max_pixels=16777216)
result = audit_manifest("video.mkv", "samples/manifest.json", max_seconds=120, max_pixels=16777216)
print(result["status"])  # pass, fail, or incomplete

batch = audit_dataset("dataset.json", "dataset-audit", max_seconds=30, max_pixels=4194304)
print(batch["summary"])  # counts only; aggregate JSON is written transactionally

# Opt in to atomic per-item checkpoints and offline fleet reporting:
batch = audit_dataset("dataset.json", "dataset-audit-resume", max_seconds=30, resume=True)

summary = scan_video("video.mkv")  # frame_count + index_sha256; no frame list
# Explicit legacy inspection only; avoid this for large/untrusted inputs:
rows = scan_video("video.mkv", include_frames=True)["frames"]
```

## Existing tools and intended use

[PyAV](https://pyav.org/) exposes FFmpeg timestamps. [TorchCodec](https://meta-pytorch.org/torchcodec/stable/generated/torchcodec.decoders.VideoDecoder.html) already provides exact/time-based decoding and frame metadata. [FiftyOne](https://docs.voxel51.com/user_guide/using_views.html#frame-views) already offers frame views and video exploration.

FrameLedger's narrower job is a **re-decodable sampling contract with inspectable evidence**. It does not claim novel decoding or replace these libraries. If your pipeline already preserves and independently verifies all of this metadata, the extra tool may add little value.

## Development and verification status

```sh
python -m pip install . build
python -m unittest discover -s tests -v
python scripts/test_mutants.py  # requires both ffmpeg and ffprobe; mutates private copies only
python -m build
```

Tests use handwritten rational selection oracles, real self-authored videos, separate ffprobe observations when available, PNG/manifest tampering, repeated truncation rejection, logging restoration, exact-fraction round trips, bounded streaming-memory instrumentation, time/pixel budget exhaustion, mixed dataset batches, per-item failure locations, timestamp-normalized byte stability, publication-race controls, interruption/resume invalidation, corrupt-artifact recovery, a 1,000-item offline dashboard, and failure/incomplete status checks. The normal Python matrix tests the installed wheel without a source `PYTHONPATH`. A separate non-skipping Ubuntu media job installs and verifies both `ffmpeg -version` and `ffprobe -version`, then runs the full suite, explicit H264/B-frame and truncated-media tests, every named mutant, distribution builds and an outside-checkout demo. Missing media tools fail that job; they are not silently skipped. Whether the job is required for merge depends on external branch-protection settings. Local non-media runs can still report visible skips.

An independent first review identified boundary defects; an independent re-review then confirmed several fixes and found four remaining gaps: mixed-separator UNC paths reaching drive queries, confirmed metadata failures masked by version incomparability, non-transactional report publication, and origin/domain contradictions escaping as bare errors. Version 0.1.1 addresses these with targeted regression tests, and the source archive now carries its test helpers, mutation script and demo pages with a build-from-sdist verifier. **A fresh independent re-review of 0.1.1 is still outstanding.** Treat this as an early, explicitly scoped release—not a production certification. External real-world user validation is also outstanding.

Issues are most useful with a small synthetic video, exact command, versions and expected frame identity. Do not upload private footage. New decoder/format adapters need their own timestamp and provenance contract.

## License and provenance

Original code and procedural demo media: MIT. PyAV is BSD-3-Clause; NumPy and Pillow retain their own licenses. FFmpeg components used by PyAV wheels retain the licenses of their actual builds; this repository does not bundle standalone FFmpeg binaries or redistribute a Python environment. Consult the installed dependency notices before redistributing an application bundle. AI assistance was used in implementation and review; claims are bounded by executable evidence, not authorship marketing.

## Quickstart and support

### Problem
Preserve exact frame-sampling evidence by exporting frames under an explicit time contract and auditing them with a fresh source decode.

### Install
```sh
python -m pip install .
```

### Success
```sh
frameledger demo --out demo-output
```
Expected: The self-authored VFR video produces a passing valid audit and a detected tampered audit; exit 0.

### Deliberate failure
```sh
frameledger audit demo-output/synthetic-vfr.mkv demo-output/samples/tampered-manifest.json --out tampered-audit
```
Expected: The deliberately changed PTS is reported as a mismatch and exits 1.

### Evidence and coverage boundaries
Evidence uses handwritten rational-selection oracles, real self-authored videos, fresh ffprobe observations when available, PNG/manifest tampering, truncation rejection, logging restoration, exact-fraction round trips, streaming-memory instrumentation, budget-exhaustion controls, deterministic mixed-batch checks and publication-race controls. The required Ubuntu media lane verifies FFmpeg/ffprobe and runs real codec, truncation and mutation checks. It proves consistency for the supplied file and recorded tools, not recording completeness or cross-version decoder equality.

### Support status
Version 0.1.4 supports Python 3.11+ with PyAV and local FFmpeg/ffprobe. CI keeps the normal Python matrix and adds a non-skipping Ubuntu media job with verified codec tools and mandatory mutation controls. The streaming, transaction and callback-isolation changes have completed independent scoped re-review; external real-world validation remains outstanding. Maintenance is best-effort with no SLA.

### Limitations
Output is CPU RGB24 in raw decoded orientation. Audio sync, HDR/colorimetric fidelity, rotation-aware presentation, GPU behavior, browser-accurate seeking, and cross-version decoder equality are not proven. The tool is not an OS security sandbox for hostile codec inputs.
