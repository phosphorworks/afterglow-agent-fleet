#!/bin/sh
# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Reports the state of a coding agent to Agent Fleet: Claude Code, Antigravity
# (agy) and other agents, with their subagents.
#
#   aglow-agent-hook.sh STATE [MESSAGE...]   STATE: working, blocked, done, error or idle
#   aglow-agent-hook.sh --hook [--wait]      a Claude Code hook event on stdin
#   aglow-agent-hook.sh --agy [--wait]       an Antigravity hook event on stdin
#   aglow-agent-hook.sh --statusline [-- COMMAND...]
#                                            the status line JSON of Claude Code on stdin
#
# With --wait, a permission request or a question of Claude Code also goes to
# the "Needs you" tab of Agent Fleet, and the hook waits for the answer there.
# With --agy --wait, a PreToolUse event of Antigravity does the same.
# --statusline sets the user variables agent_context and agent_limits, then
# gives the JSON to COMMAND and prints what COMMAND prints.
#
# The state goes to the terminal of the agent as an OSC 7501 report, else through
# `aglow run agent-fleet report`. agent_hook.py beside this file does the work.
# Without python3, only STATE works, its MESSAGE keeps only printable ASCII,
# a hook event does nothing, and --statusline only runs COMMAND.
# AFTERGLOW_AGENT_NAME names the agent in the sidebar and the pane header.
# An unknown STATE exits with status 1. --statusline exits with the status of
# COMMAND. Everything else exits with status 0.

set -u

SELF=$(readlink -f -- "$0" 2>/dev/null) || SELF=$0
HOOK_DIR=$(dirname -- "$SELF")

case "${1:-}" in
    --hook | "")
        MODE=hook
        ;;
    --agy)
        MODE=agy
        ;;
    --statusline)
        MODE=statusline
        ;;
    *)
        MODE=report
        ;;
esac
if [ "$MODE" != report ] && [ $# -gt 0 ]; then
    shift
fi

if command -v python3 >/dev/null 2>&1 && [ -f "$HOOK_DIR/agent_hook.py" ]; then
    exec python3 -I "$HOOK_DIR/agent_hook.py" "$MODE" "$@"
fi

# Without python3
if [ "$MODE" = statusline ]; then
    [ "${1:-}" != -- ] || shift
    [ $# -gt 0 ] || exit 0
    exec "$@"
fi
if [ "$MODE" = agy ]; then
    printf '{}\n'
    exit 0
fi
[ "$MODE" = report ] || exit 0
STATE=$1
shift
case "$STATE" in
    working | blocked | done | error | idle) ;;
    *)
        echo "usage: aglow-agent-hook.sh <working|blocked|done|error|idle> [MESSAGE...]" >&2
        exit 1
        ;;
esac
in_afterglow=
if [ -n "${AFTERGLOW_PANE_ID:-}" ] || [ -n "${AFTERGLOW_SOCKET:-}" ] || [ "${TERM_PROGRAM:-}" = afterglow ] \
    || [ "${AFTERGLOW_FORCE_OSC:-}" = 1 ]; then
    in_afterglow=1
fi
case "${TERM:-}" in *afterglow*) in_afterglow=1 ;; esac
[ -n "$in_afterglow" ] || exit 0

# Printable ASCII only: the shell cannot check UTF-8 or find the C1 controls,
# and the terminal refuses a whole report that has either. A message over 400
# characters goes away.
MESSAGE=$(printf '%s' "$*" | LC_ALL=C tr -c '\040-\176' ' ')
[ "${#MESSAGE}" -le 400 ] || MESSAGE=
BODY="state=$STATE"
if [ -n "$MESSAGE" ]; then
    BODY="$BODY:msg=$(printf '%s' "$MESSAGE" | base64 | tr -d '\n')"
fi
if { printf '\033]7501;%s\007' "$BODY" >/dev/tty; } 2>/dev/null; then
    exit 0
fi
if [ -n "${AFTERGLOW_PANE_ID:-}" ] && command -v aglow >/dev/null 2>&1; then
    if [ -n "$MESSAGE" ]; then
        aglow run agent-fleet report "$STATE" "$MESSAGE" </dev/null >/dev/null 2>&1
    else
        aglow run agent-fleet report "$STATE" </dev/null >/dev/null 2>&1
    fi
fi
exit 0
