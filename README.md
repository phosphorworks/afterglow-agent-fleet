<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

# afterglow-agent-fleet

An [Afterglow](https://github.com/phosphorworks/Afterglow) package for Mission Control over coding agents across Git
worktrees, bot fleets and mux sessions.

## Use

Open the Fleet Deck overlay from the top bar `[Deck]` button, the Fleet Menu (`k`), or the command line:

```sh
aglow run agent-fleet deck
aglow run agent-fleet tasks
aglow run agent-fleet dispatch
```

Bind `script:agent-fleet.deck` (for example to `Leader, F`) or `script:agent-fleet.tasks` in Afterglow's keybinds to
open the overlay from the keyboard. Drag the right border of the left rail to resize it between 24 and 64 columns.

## Features

- **Scrollable top tab bar**: Keeps the sidebar toggle, wide scrollable tabs, a compact alert badge, and quick buttons
  for Fleet Deck, Overview and Inspector.
- **Unified bottom status bar**: Shows clickable pills for build slots, bot uptime, tasks, PR waits, hidden sessions,
  and focused Git or PR state.
- **Adaptive left rail**: Defaults to 38 columns and drags between 24 and 64 columns. Deduplicates panes linked to
  provider sections and hides empty sections.
- **On-demand Fleet Deck overlay**: Shows five tabs (`Tasks`, `Bots & Quotas`, `Needs You`, `Changes & PR`,
  `Slots & Ops`) with live `/` filtering and direct actions.
- **Interactive Git diff review**: Displays working, staged and branch diffs and sends inline comments back to the
  agent pane.
- **Task auto-spawn**: Polls `dispatch_command` or watches `dispatch_watch` and opens fresh worker tabs when slots and
  quotas allow.

## Requirements

| Program | Use |
| --- | --- |
| Afterglow with `afterglow pkg` | Runs the package and its rim and overview shaders |
| `python3` | Runs the Git and PR probes, diff review, Fleet Deck overlay and agent hooks |
| `git` | Shows worktrees, branch status and diffs |
| `gh` (optional) | Shows PR status, CI checks and review comments |

## Install

Install the package in Afterglow's package library, enable it, and install its hook wrappers.

1. Clone the repository into the package library under the directory name `agent-fleet`:

   ```sh
   git clone https://github.com/phosphorworks/afterglow-agent-fleet \
       ~/.local/share/phosphor-works/afterglow/packages/agent-fleet
   ```

2. Enable the package:

   ```sh
   afterglow pkg enable agent-fleet
   ```

3. Read and approve the requested permissions.
4. Install the `aglow-agent-hook` and `aglow-session-start` hook wrappers into `~/.local/bin`:

   ```sh
   sh ~/.local/share/phosphor-works/afterglow/packages/agent-fleet/hooks/install-hooks.sh
   ```

Result: Afterglow loads `agent-fleet` immediately and agent hooks report state, subagents and permission requests.

### Update

1. Pull the latest commits:

   ```sh
   git -C ~/.local/share/phosphor-works/afterglow/packages/agent-fleet pull
   ```

2. If the package requests new permissions, run `afterglow pkg enable agent-fleet` again and approve them.

### Remove

1. Remove the hook wrappers:

   ```sh
   sh ~/.local/share/phosphor-works/afterglow/packages/agent-fleet/hooks/install-hooks.sh --uninstall
   ```

2. Disable and delete the package:

   ```sh
   afterglow pkg disable agent-fleet
   rm -rf ~/.local/share/phosphor-works/afterglow/packages/agent-fleet
   ```

### Work on the package

Link your checkout into Afterglow's user scripts directory to test local edits without permission approval:

```sh
ln -s "$PWD/afterglow-agent-fleet" ~/.config/phosphor-works/afterglow/scripts/agent-fleet
```

## Configuration

Set options under `Scripts.config.agent-fleet` in Afterglow's `config.json` or a window profile. Run
`afterglow pkg info agent-fleet` to inspect every option.

| Option | Default | Effect |
| --- | --- | --- |
| `sidebar_width` | `38` | Initial left rail width in columns (resizable 24-64) |
| `inspector` | `false` | Optional right inspector (toggle with `toggle-inspector`) |
| `inspector_width` | `40` | Right inspector width in columns |
| `panel_command` | `[]` | Command returning panel JSON (such as `["nocti", "fleet", "panel"]`) |
| `panel_refresh_seconds` | `15` | Poll interval in seconds for `panel_command` |
| `dispatch_command` | `[]` | Command returning `{ "spawn": [...] }` JSON (such as `["nocti", "fleet", "dispatch-ready"]`) |
| `dispatch_watch` | `""` | File path watched via `watch_file` for immediate dispatch |
| `auto_spawn` | `true` | Spawn fresh worker tabs when `dispatch_command` returns ready tasks |
| `auto_spawn_open` | `"tab"` | Worker placement: `"tab"` (new tab) or `"detached"` (detached mux session) |
| `sections` | `[]` | Sidebar provider sections (empty sections hide unless `hide_when_empty: false`) |
| `needs_command` | `[]` | External command returning rows for the Needs You queue |

SQLite in WAL mode writes to `<db>-wal` rather than the main database file until a checkpoint. Point `dispatch_watch`
at the `-wal` file or a dedicated trigger file, or rely on `dispatch_refresh_seconds` polling.

## Testing

Run the Python unit, hook, diff-review and Fleet Deck test suites:

```sh
python3 -I -m unittest discover -s tests -p 'test_*.py' -v
```

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

The Luau modules, Python tools, hook scripts and shader packs are `GPL-3.0-or-later`. Configuration files,
`package.json` and shader `metadata.json` files are `CC0-1.0`. License texts are in `LICENSES/`.
