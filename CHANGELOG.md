# Changelog

## Unreleased

- Stream the canonical frame index with bounded metadata memory, preserve schema-1 index hashes, and retain only selected records during two-pass sampling and audit; `scan_video(include_frames=True)` remains an explicit legacy inspection opt-in.
- Publish sample and demo outputs through the shared exclusive transaction helper, including fail-closed destination-race handling and bounded permission retries.
- Require an Ubuntu media CI job with verified FFmpeg/ffprobe, installed-wheel tests, H264/B-frame and truncated-media regressions, and every named mutant.
- Align public governance, bilingual quickstarts, issue templates, and documentation validation.

## 0.1.2

- Current source version. Publication status and supported environments are documented in [README.md](README.md).
