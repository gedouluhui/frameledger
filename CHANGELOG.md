# Changelog

## 0.1.4 — 2026-11-30

## Unreleased

- Add opt-in `batch --resume` with atomic, checksummed per-item checkpoints keyed by entry position/path, source and sample-evidence hashes, decoder fingerprint, tool version, and budgets; unchanged completed items skip while changed or corrupt evidence reruns, and interrupted state remains incomplete.
- Add a self-contained root `index.html` fleet dashboard with status counts, text/status/finding-code filters, item and report deep links, located finding codes, and offline 50-item static pagination, covered by a 1,000-item regression.
- Document resumable fleet operation and run CI for explicit `v*` tags while preserving branch, pull-request, and manual triggers.

## 0.1.3 — 2026-11-29

- Recover crashed POSIX publication by atomically moving a matching empty destination reservation into private no-replace recovery state, verifying its identity before cleanup, and recognizing completed exchanges by their private reservation and published payload identities.
- Publish POSIX directories by atomically exchanging the staged payload with a verified reservation using Linux `renameat2(RENAME_EXCHANGE)` or macOS `renamex_np(RENAME_SWAP)`; identity conflicts preserve private state, and unsupported POSIX platforms fail closed.
- Record exact destination, transaction, stage, and payload ownership for new stages; stale cleanup ignores unmarked files/directories and prefix-colliding transactions, while output cleanup preserves temporary state on ownership conflicts.
- Complete independent scoped re-review of streaming selection, crash-recoverable publication and callback isolation.
- Current source version. Publication status and supported environments are documented in [README.md](README.md).

- Stream the canonical frame index with bounded metadata memory, preserve schema-1 index hashes, and retain only selected records during two-pass sampling and audit; `scan_video(include_frames=True)` remains an explicit legacy inspection opt-in.
- Publish sample and demo outputs through a shared OS-guarded transaction with crash-recoverable stale-stage cleanup, atomic POSIX destination reservation, fail-closed destination races and bounded permission retries.
- Add executing two-pass sampling/audit regressions, frozen baseline index-hash evidence, and deep callback-row isolation; use literal stale-stage prefixes and best-effort guard release.
- Add a non-skipping Ubuntu media CI job with verified FFmpeg/ffprobe, installed-wheel tests, H264/B-frame and truncated-media regressions, and every named mutant; branch-protection requirements remain external.
- Align public governance, bilingual quickstarts, issue templates, and documentation validation.

## 0.1.2

- Current source version. Publication status and supported environments are documented in [README.md](README.md).
