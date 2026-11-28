# Contributing

Contributions of focused fixes, reproducible counterexamples, and documentation improvements are welcome. Read the README support status and limitations before proposing work.

## Before you start

- Use synthetic, self-generated, or fully sanitized inputs. Never post credentials, private datasets, model weights, prompts, databases, videos, or personal filesystem paths.
- Search existing issues and pull requests before opening a duplicate.
- For a behavior change, add a failing regression test first and show the named assertion fail before the fix.
- Keep claims bounded by executable evidence. Do not invent benchmarks, users, adoption, release URLs, or compatibility results.

## Development setup

Supported version: **0.1.3**. Install and run the primary test command:

```sh
python -m pip install . build
python -m unittest discover -s tests -v
python scripts/check_docs.py
```

The install and test commands above exercise the installed wheel; do not add a source `PYTHONPATH` that could hide packaging defects. For media changes, install both FFmpeg and ffprobe, verify `ffmpeg -version` and `ffprobe -version`, then run the H264/B-frame and truncated-media tests plus `python scripts/test_mutants.py`. CI makes these checks mandatory in a separate Ubuntu media job while retaining the normal Python matrix. If an optional integration dependency is unavailable locally, report the exact skip or failure instead of treating it as a pass.

## Pull requests

- Keep the change scoped and explain the problem, contract, and evidence.
- Preserve existing CLI/API/report semantics unless the pull request explicitly revises the contract and updates tests and documentation.
- Add positive and negative controls for security, correctness, or output-publication changes.
- Do not add runtime network access, telemetry, hidden dependencies, or unsupported compatibility claims without an explicit design discussion.
- Run the relevant tests plus `python scripts/check_docs.py`, and state any environment you could not verify.
- Contributions are provided under the repository's MIT license; third-party dependencies retain their own licenses.

## Reporting issues

Use the bug or feature template. Include Python/Node and OS versions, package version or commit, the exact command, minimal sanitized input, expected and actual results, and whether the issue reproduces from an installed package. For vulnerabilities, follow [SECURITY.md](SECURITY.md) instead of opening a public issue.
