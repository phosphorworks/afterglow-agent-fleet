#!/bin/sh
# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
#
# The SessionStart hook of a coding agent (Claude Code, Antigravity). In a pane
# of Afterglow, it prints a short card that tells the agent when Afterglow helps
# more than one-shot shell commands, and a card of rules for a subagent.
# Outside Afterglow it prints nothing (with --agy, an empty JSON object).
#
#   aglow-session-start.sh           Claude Code or Antigravity, from the event on stdin
#   aglow-session-start.sh --claude  text for Claude Code
#   aglow-session-start.sh --agy     the injectSteps JSON of Antigravity
#
# agent_hook.py beside this file does the work.

set -u

SELF=$(readlink -f -- "$0" 2>/dev/null) || SELF=$0
HOOK_DIR=$(dirname -- "$SELF")
MODE=${1:-auto}

if command -v python3 >/dev/null 2>&1 && [ -f "$HOOK_DIR/agent_hook.py" ]; then
    exec python3 -I "$HOOK_DIR/agent_hook.py" session-start "$MODE"
fi

# Without python3
in_afterglow=
if [ -n "${AFTERGLOW_PANE_ID:-}" ] || [ -n "${AFTERGLOW_SOCKET:-}" ] || [ "${TERM_PROGRAM:-}" = afterglow ]; then
    in_afterglow=1
fi
case "${TERM:-}" in *afterglow*) in_afterglow=1 ;; esac
if [ "$MODE" = --agy ]; then
    printf '{}\n'
    exit 0
fi
[ -n "$in_afterglow" ] || exit 0
printf 'Afterglow terminal integration is active (pane=%s). Use the afterglow MCP tools, afterglow ctl or aglow for interactive programs, dev servers, the text of other panes and previews. The afterglow-terminal skill tells how.\n' \
    "${AFTERGLOW_PANE_ID:-none}"
