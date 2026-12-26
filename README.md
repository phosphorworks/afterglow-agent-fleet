<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

# afterglow-agent-fleet

An [Afterglow](https://github.com/phosphorworks/Afterglow) package for Mission Control over coding agents across Git
worktrees, bot fleets and mux sessions.

## Use

Open the fleet dashboard from the pinned `◆ Fleet` tab or the `[Deck]` button of the top bar, or from the command
line. The Fleet Deck overlay opens from the Fleet Menu (`k`) or the command line:

```sh
aglow run agent-fleet dashboard
aglow run agent-fleet deck
aglow run agent-fleet tasks
aglow run agent-fleet dispatch
```

Bind `script:agent-fleet.dashboard`, `script:agent-fleet.deck` (for example to `Leader, F`) or
`script:agent-fleet.tasks` in Afterglow's keybinds to open them from the keyboard. Drag the right border of the left
rail to resize it between 24 and 64 columns.

### Fleet dashboard

The dashboard shows one card for each agent pane, with the agents that need you first. A card shows the state, the
step, the progress, the context window, the branch with its changes, the pull request and the request of the agent.
Detached mux sessions and open tasks follow the agents. From 150 columns, a drawer at the right shows the detail of
the selected agent. Below 76 columns, the cards are in one column.

The dashboard is a tab of its own, first in the window. `dashboard` shows the tab, and opens it when the window has
none. The tab reads the state of the fleet again at each `dashboard_refresh_seconds`, and it stays open when you
answer a request or spawn a task. The same view is tab `0` of the Fleet Deck overlay (`deck fleet`).

| Key | Effect |
| --- | --- |
| `h` `j` `k` `l`, arrows | Move the cursor |
| `Enter` | Go to the pane of the agent, attach the session, or spawn the task |
| `a`, `d` | Allow or deny the permission request of the selected agent |
| `n` | Go to the next agent that needs you |
| `t` | Switch between the grid and the table |
| `c` | Go to the next state chip (`All`, `Needs you`, `Working`, `Done`, `Idle`) |
| `/` | Filter by name, step, branch or host |
| `v`, `o` | Open the diff or the pull request of the selected agent |
| `0` to `5` | Go to a tab of the Fleet Deck |
| `Escape` | Clear the filter and the chip (in the overlay: close) |
| `q` | Close the dashboard |

The pointer selects a card or a row, and a press on the selected one goes to its pane. A press on a chip or on a tab
selects it. The wheel moves the cursor.

A view of the Fleet Deck gets a token in its environment, and sends it with the `snapshot` and `act` commands. Thus
a program in another pane gets no snapshot and answers no request with these commands.

## Features

- **Scrollable top tab bar**: Keeps the sidebar toggle, wide scrollable tabs, a compact alert badge, and quick buttons
  for Fleet Deck, Overview and Inspector.
- **Unified bottom status bar**: Shows clickable pills for build slots, bot uptime, tasks, PR waits, hidden sessions,
  and focused Git or PR state.
- **Adaptive left rail**: Defaults to 38 columns and drags between 24 and 64 columns. Deduplicates panes linked to
  provider sections and hides empty sections.
- **Fleet dashboard**: Shows each agent as a card or a table row in a pinned tab, with its request and the keys
  that answer it. It follows the theme of the window.
- **On-demand Fleet Deck overlay**: Shows six tabs (`Fleet`, `Tasks`, `Bots & Quotas`, `Needs You`, `Changes & PR`,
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
| `ssh` (optional) | Polls read-only remote build slot occupancy on eligible SSH hosts |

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
| `dashboard` | `"tab"` | Where the fleet dashboard shows: `"tab"` (pinned tab), `"overlay"` (Fleet Deck overlay) or `"off"` |
| `dashboard_view` | `"grid"` | First view of the dashboard: `"grid"` (cards) or `"table"` (one row for each agent) |
| `dashboard_refresh_seconds` | `2` | Seconds between two reads of the live state by the dashboard (1-60) |
| `sidebar` | `"auto"` | Left rail: `true`, `false`, or `"auto"`, which shows it only when `dashboard` is `"off"` |
| `sidebar_width` | `38` | Initial left rail width in columns (resizable 24-64) |
| `inspector` | `false` | Optional right inspector (toggle with `toggle-inspector`) |
| `inspector_width` | `40` | Right inspector width in columns |
| `panel_command` | `[]` | Command returning panel JSON (such as `["nocti", "fleet", "panel"]`) |
| `panel_refresh_seconds` | `15` | Poll interval in seconds for `panel_command` |
| `remote_slots_poll_seconds` | `20` | Seconds between read-only SSH slot polls for eligible remote systems (0 disables polling, or 5-300) |
| `dispatch_command` | `[]` | Command returning `{ "spawn": [...] }` JSON (such as `["nocti", "fleet", "dispatch-ready"]`) |
| `dispatch_watch` | `""` | File path watched via `watch_file` for immediate dispatch |
| `auto_spawn` | `true` | Spawn fresh worker tabs when `dispatch_command` returns ready tasks |
| `auto_spawn_open` | `"tab"` | Worker placement: `"tab"` (new tab) or `"detached"` (detached mux session) |
| `sections` | `[]` | Sidebar provider sections (empty sections hide unless `hide_when_empty: false`) |
| `needs_command` | `[]` | External command returning rows for the Needs You queue |

SQLite in WAL mode writes to `<db>-wal` rather than the main database file until a checkpoint. Point `dispatch_watch`
at the `-wal` file or a dedicated trigger file, or rely on `dispatch_refresh_seconds` polling.

When `dispatch_command` runs `fleet dispatch-ready`, the package appends `--live-panes` from the live panes unless
`dispatch_command` already passes `--live-panes`. It forwards `--db` from `dispatch_command` to `tasks worker` updates.
Failed spawns release their lease with `tasks worker <task-id> --release`, and closed worker panes report
`--pane <pane-id> --state exited`.

## Testing

Run the Python unit, hook, diff-review and Fleet Deck test suites:

```sh
python3 -I -m unittest discover -s tests -p 'test_*.py' -v
```

Run the dashboard in a nested KWin, with a private session, after a change to the dashboard or its commands. Add
`--columns 56` for a narrow window, and `--artifacts DIR` for screenshots:

```sh
python3 tests/dashboard_smoke.py /path/to/afterglow
```

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

The Luau modules, Python tools, hook scripts and shader packs are `GPL-3.0-or-later`. Configuration files,
`package.json` and shader `metadata.json` files are `CC0-1.0`. License texts are in `LICENSES/`.
