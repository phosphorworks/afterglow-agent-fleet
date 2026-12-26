<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: CC0-1.0 -->

<!-- BEGIN shared: tools/sync writes this block from workspace/sync/claude-header.md. Change it there. -->
# afterglow-agent-fleet

This file has two parts. The rules that every phosphor-works repository follows come first, from the conventions of
the workspace repository, imported below. The sections after them belong to this repository only: what it is, its
layout, how to build and test it, and its own rules, code, skills and agents, and links to the other repositories.
A section here does not repeat a convention. When a section and the conventions disagree, change one of them so
that they agree.

The Claude Code tooling comes from the plugins that `.claude/settings.json` enables and `workspace/tools/setup`
installs. The `phosphor-works` plugin has the command guard, the shared skills (`phosphor-works:build`, `debug`,
`code-audit`, `record-lesson`, `new-repo`), the shared reviewers, and the lesson index, which adds the lessons that
fit each prompt.

@../workspace/claude/conventions.md
<!-- END shared -->

## Overview

The standalone [Afterglow](https://github.com/phosphorworks/Afterglow) Luau package for Agent Fleet Mission Control. It
provides the scrollable top tab bar, unified bottom status bar, adaptive left rail, optional right inspector, on-demand
Fleet Deck overlay, interactive diff review, task auto-spawning and agent hook wrappers.

## Layout

| Path | What |
| --- | --- |
| `package.json` | Afterglow package manifest (ID `agent-fleet`), permissions, options, commands and shaders |
| `init.luau`, `*.luau` | Luau package entry point, dock builders, Fleet Deck launcher, triage, overview and spawn flows |
| `tools/` | Python helper scripts (`git_probe.py`, `gh_probe.py`, `liveness.py`, `remote_slots_probe.py`, `diff_review.py`, `fleet_deck.py`) |
| `hooks/` | Agent hook scripts and `install-hooks.sh` wrapper installer for `~/.local/bin` |
| `shaders/` | Bundled `rim` and `overview` GLSL shader packs |
| `tests/` | Python unit/contract tests (`test_tools.py`, `test_fleet_deck.py`, `test_liveness.py`, `test_remote_slots_probe.py`, `test_worker_leases.py`) and nested KWin `hide_tab_smoke.py` |

## Build and test

```sh
python3 -I -m unittest discover -s tests -p 'test_*.py' -v
```

Run `tests/hide_tab_smoke.py <afterglow-binary>` in a nested KWin session when changing tab hiding or mux behavior.

## Rules

- Keep top-level `local` declarations in `init.luau` well below Luau's 200-local chunk limit by grouping state into
  tables.
- Match the JSON contracts emitted by `nocti fleet panel` and `nocti fleet dispatch-ready` when editing `deck.luau`,
  `footer.luau` or `tools/fleet_deck.py`.
- Keep every file listed in `package.json` valid and licensed under `GPL-3.0-or-later` or `CC0-1.0` (`REUSE.toml`).
