# Security Policy

## Reporting a vulnerability

Please report security issues privately through GitHub's **private vulnerability reporting**:
open the repository's **Security** tab and choose **Report a vulnerability**. Do not open a
public issue for a suspected vulnerability.

Include what you found, how to reproduce it, and the version (`package.json` / git tag) or
commit you tested. You should get an acknowledgement within a few days; fixes are released
as a new tag and noted in [`docs/CHANGELOG.md`](docs/CHANGELOG.md).

## Scope

In scope:

- The installers (`install.sh`, `install.ps1`, `bin/install.mjs`, `ides/install_targets.py`):
  files they write, replace or merge, and links they create on `PATH`.
- The runtime helpers in `plugins/infrastructure/tools/` (`wrap-tool`, `stage-done`, the
  `wrap-*.sh` wrappers and the MCP adapters): command construction, argument handling,
  scheduler submission and file writes.
- The memory tooling (`memory_root.py`, `distill.py`, `tools/qor_trends.py`).
- Prompt content that could make an agent run destructive commands or leak data.

Out of scope: vulnerabilities in the EDA tools, PDKs, schedulers or AI assistants this suite
drives; report those to their vendors.

## Handling of design data

The agents work on your design files locally and run your EDA tools through `wrap-tool`.
Nothing in this repository sends design data to a network service. The memory store
(`~/.local/share/chip-design-agents/analog/memory` by default) holds run metrics and notes;
treat it as design-confidential and keep it out of shared or public locations.
