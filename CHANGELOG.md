# Changelog

## Unreleased

- Stream the canonical frame index with bounded metadata memory, preserve schema-1 index hashes, and retain only selected records during two-pass sampling and audit; `scan_video(include_frames=True)` remains an explicit legacy inspection opt-in.
- Publish sample and demo outputs through a shared OS-guarded transaction with crash-recoverable stale-stage cleanup, atomic POSIX destination reservation, fail-closed destination races and bounded permission retries.
- Add executing two-pass sampling/audit regressions, frozen baseline index-hash evidence, and deep callback-row isolation; use literal stale-stage prefixes and best-effort guard release.
- Add a non-skipping Ubuntu media CI job with verified FFmpeg/ffprobe, installed-wheel tests, H264/B-frame and truncated-media regressions, and every named mutant; branch-protection requirements remain external.
- Align public governance, bilingual quickstarts, issue templates, and documentation validation.

## 0.1.2

- Current source version. Publication status and supported environments are documented in [README.md](README.md).
