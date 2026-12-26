#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit and contract tests for worker lease release, pane-close exit reporting, and live-panes forwarding."""

import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]


def extract_function(source: str, signature_prefix: str) -> str:
    """Extracts a top-level Luau function body from signature_prefix through its matching `end`."""
    idx = source.find(signature_prefix)
    if idx < 0:
        raise AssertionError(f"missing function {signature_prefix!r}")
    end_match = re.search(r"^end\b", source[idx:], re.MULTILINE)
    if not end_match:
        raise AssertionError(f"unterminated function {signature_prefix!r}")
    return source[idx : idx + end_match.end()]


def find_call_args(source: str, callee: str) -> list[list[str]]:
    """Returns the top-level comma-separated argument strings for every call to `callee(...)`."""
    calls: list[list[str]] = []
    pattern = re.compile(re.escape(callee) + r"\(")
    for match in pattern.finditer(source):
        i = match.end()
        depth = 1
        start = i
        args: list[str] = []
        in_str: str | None = None
        while i < len(source) and depth > 0:
            ch = source[i]
            if in_str:
                if ch == "\\" and i + 1 < len(source):
                    i += 2
                    continue
                if ch == in_str:
                    in_str = None
            else:
                if ch in ('"', "'"):
                    in_str = ch
                elif ch in "({[":
                    depth += 1
                elif ch in ")}]":
                    depth -= 1
                    if depth == 0:
                        args.append(source[start:i].strip())
                        break
                elif ch == "," and depth == 1:
                    args.append(source[start:i].strip())
                    start = i + 1
            i += 1
        calls.append(args)
    return calls


LUAU_BEHAVIOR_SUITE = r"""
local function deepEq(a, b)
    if type(a) ~= type(b) then
        return false
    end
    if type(a) ~= "table" then
        return a == b
    end
    for k, v in pairs(a) do
        if not deepEq(v, b[k]) then
            return false
        end
    end
    for k in pairs(b) do
        if a[k] == nil then
            return false
        end
    end
    return true
end

local function fmt(v)
    if type(v) ~= "table" then
        return tostring(v)
    end
    local parts = {}
    for k, val in pairs(v) do
        table.insert(parts, tostring(k) .. "=" .. fmt(val))
    end
    table.sort(parts)
    return "{" .. table.concat(parts, ", ") .. "}"
end

local function assertEq(actual, expected, msg)
    if not deepEq(actual, expected) then
        error((msg or "assertEq failed") .. "\n  actual:   " .. fmt(actual) .. "\n  expected: " .. fmt(expected))
    end
end

local function assertTrue(cond, msg)
    if not cond then
        error(msg or "assertTrue failed")
    end
end

afterglow = {
    exec = function(name, command, opts)
        return { kind = "exec", name = name, command = command, opts = opts }
    end,
    cancel = function(name)
        return { kind = "cancel", name = name }
    end,
    request = function(id, effect)
        return { kind = "request", request_id = id, effect = effect }
    end,
    new_tab = function(anchor, cwd, command, opts)
        return { kind = "new_tab", anchor = anchor, cwd = cwd, command = command, opts = opts }
    end,
    mux_new = function(spec)
        return { kind = "mux_new", spec = spec }
    end,
    notify = function(title, body, pane)
        return { kind = "notify", title = title, body = body, pane = pane }
    end,
    set_title = function(pane, title)
        return { kind = "set_title", pane = pane, title = title }
    end,
    watch_file = function(name, path)
        return { kind = "watch_file", name = name, path = path }
    end,
    timer = function(name, delay, repeatMs)
        return { kind = "timer", name = name, delay = delay, repeat_ms = repeatMs }
    end,
    signal = function(pane, channel, value)
        return { kind = "signal", pane = pane, channel = channel, value = value }
    end,
    dock = function(...)
        return { kind = "dock" }
    end,
    end_key_mode = function()
        return { kind = "end_key_mode" }
    end,
    panes = function(terminal, kind, target)
        local out = {}
        for _, p in ipairs((terminal and terminal.panes) or {}) do
            if kind == "pane" and p.id == target then
                table.insert(out, p)
            end
        end
        return out
    end,
}

local deck = require("deck")
local json = require("json")

local function okAdd(out, eff)
    table.insert(out, eff)
    return true
end

local function baseConfig(extra)
    local cfg = {
        dispatch_command = { "/opt/custom/fleetctl", "fleet", "dispatch-ready", "--db", "/tmp/fleet.db" },
        dispatch_refresh_seconds = 15,
        panel_command = { "/opt/custom/fleetctl", "fleet", "panel", "--db", "/tmp/fleet.db" },
        panel_refresh_seconds = 15,
        auto_spawn = true,
        auto_spawn_open = "tab",
        default_agent = "claude",
        agents = {},
    }
    if extra then
        for k, v in pairs(extra) do
            cfg[k] = v
        end
    end
    return cfg
end

local termWithAnchor = {
    active_pane = 10,
    panes = { { id = 10, window = 1, cwd = "/tmp" }, { id = 3, window = 1, cwd = "/tmp" } },
    windows = { { id = 1 } },
}

-- 1. Early-return failure: invalid directory -> --release --bot --state failed --db
do
    local ds = deck.new()
    local out = {}
    local spawned = deck.handleDispatchOutput(
        ds, baseConfig(), {}, okAdd, okAdd, out, termWithAnchor,
        json.encode({ spawn = { { task = "T-11", bot = "alpha-bot", directory = "relative/path" } } })
    )
    assertEq(spawned, false)
    assertEq(#out, 1)
    assertEq(out[1].name, "worker-rec:T-11")
    assertEq(out[1].command, {
        "/opt/custom/fleetctl", "tasks", "worker", "T-11",
        "--release", "--bot", "alpha-bot", "--state", "failed",
        "--reason", "invalid worker directory", "--db", "/tmp/fleet.db",
    })
    assertEq(out[1].opts.env, { NOCTI_FLEET_REFRESH = "0" })
    assertEq(ds.pending_workers["T-11"], nil)
end

-- 2. Early-return failure: no anchor in tab mode -> --release --bot --state pending --db
do
    local ds = deck.new()
    local out = {}
    local spawned = deck.handleDispatchOutput(
        ds, baseConfig(), {}, okAdd, okAdd, out, { active_pane = 0, panes = {} },
        json.encode({ spawn = { { task = "T-12", bot = "beta-2", directory = "/tmp/work" } } })
    )
    assertEq(spawned, false)
    assertEq(#out, 1)
    assertEq(out[1].command, {
        "/opt/custom/fleetctl", "tasks", "worker", "T-12",
        "--release", "--bot", "beta-2", "--state", "pending",
        "--reason", "no anchor pane for worker tab", "--db", "/tmp/fleet.db",
    })
end

-- 3. Early-return failure: broken preset -> --release --state failed (invalid bot omitted)
do
    local ds = deck.new()
    local out = {}
    local cfg = baseConfig({
        default_agent = "broken",
        agents = {
            { id = "broken", command = { "broken-bin" }, open = "bogus" },
            { id = "claude", command = { "claude" }, open = "bogus" },
        },
    })
    local spawned = deck.handleDispatchOutput(
        ds, cfg, {}, okAdd, okAdd, out, termWithAnchor,
        json.encode({ spawn = { { task = "T-13", bot = "INVALID_BOT", directory = "/tmp/work" } } })
    )
    assertEq(spawned, false)
    assertEq(#out, 1)
    assertEq(out[1].command, {
        "/opt/custom/fleetctl", "tasks", "worker", "T-13",
        "--release", "--state", "failed",
        "--reason", "open is not split, tab or detached", "--db", "/tmp/fleet.db",
    })
end

-- 4. Early-return failure: detached preset cannot wrap env -> --release --state failed
do
    local ds = deck.new()
    local out = {}
    local cfg = baseConfig({ auto_spawn_open = "detached", default_agent = "shell" })
    local spawned = deck.handleDispatchOutput(
        ds, cfg, {}, okAdd, okAdd, out, termWithAnchor,
        json.encode({ spawn = { { task = "T-14", bot = "shell", directory = "/tmp/work" } } })
    )
    assertEq(spawned, false)
    assertEq(#out, 1)
    assertEq(out[1].command, {
        "/opt/custom/fleetctl", "tasks", "worker", "T-14",
        "--release", "--bot", "shell", "--state", "failed",
        "--reason", "preset cannot launch in a detached session", "--db", "/tmp/fleet.db",
    })
end

-- 5. Early-return failure: add(...) == false -> queued and flushed next tick
do
    local ds = deck.new()
    local out = {}
    local fullAdd = function(_, _) return false end
    local spawned = deck.handleDispatchOutput(
        ds, baseConfig(), {}, fullAdd, fullAdd, out, termWithAnchor,
        json.encode({ spawn = { { task = "T-15", bot = "gamma", directory = "/tmp/work" } } })
    )
    assertEq(spawned, false)
    assertEq(#out, 0)
    assertEq(#ds.pending_worker_ops, 1)
    local flushedOut = {}
    assertEq(deck.flushWorkerOps(ds, okAdd, flushedOut), 1)
    assertEq(#ds.pending_worker_ops, 0)
    assertEq(flushedOut[1].command, {
        "/opt/custom/fleetctl", "tasks", "worker", "T-15",
        "--release", "--bot", "gamma", "--state", "pending",
        "--reason", "worker spawn effect queue full", "--db", "/tmp/fleet.db",
    })
end

-- 6. Excess items beyond MaxLaunchPerDispatch -> released as pending
do
    local ds = deck.new()
    local out = {}
    local items = {}
    for i = 1, 4 do
        table.insert(items, { task = "T-2" .. tostring(i), bot = "bot-" .. tostring(i), directory = "/tmp/work" })
    end
    assertEq(deck.handleDispatchOutput(ds, baseConfig(), {}, okAdd, okAdd, out, termWithAnchor, json.encode({ spawn = items })), true)
    assertEq(#out, 4)
    assertEq(out[4].command, {
        "/opt/custom/fleetctl", "tasks", "worker", "T-24",
        "--release", "--bot", "bot-4", "--state", "pending",
        "--reason", "exceeded per-dispatch launch cap", "--db", "/tmp/fleet.db",
    })
end

-- 7. handleWorkerSpawnResult: nil/invalid/overflow pane_id -> releases lease once (no double-release)
for _, badPane in ipairs({ false, 0, -3, 1.5, 4294967296, math.huge, 0 / 0 }) do
    local ds = deck.new()
    local cfg = baseConfig()
    local out = {}
    deck.handleDispatchOutput(
        ds, cfg, {}, okAdd, okAdd, out, termWithAnchor,
        json.encode({ spawn = { { task = "T-30", bot = "delta", directory = "/tmp/work" } } })
    )
    local resOut = {}
    local data = badPane == false and {} or { pane_id = badPane }
    assertEq(deck.handleWorkerSpawnResult(ds, cfg, {}, 10, okAdd, okAdd, resOut, { ok = true, data = data, terminal = termWithAnchor }, "T-30"), false)
    assertEq(#resOut, 1)
    assertEq(resOut[1].command, {
        "/opt/custom/fleetctl", "tasks", "worker", "T-30",
        "--release", "--bot", "delta", "--state", "failed",
        "--reason", "worker pane id missing", "--db", "/tmp/fleet.db",
    })
    assertEq(next(ds.worker_panes), nil)
    -- Duplicate callback emits nothing.
    local dupOut = {}
    assertEq(deck.handleWorkerSpawnResult(ds, cfg, {}, 11, okAdd, okAdd, dupOut, { ok = false, error = { code = "spawn_failed" } }, "T-30"), false)
    assertEq(#dupOut, 0)
end

-- 8. handleWorkerSpawnResult: !ev.ok (transient including no_pane/out_of_scope -> pending, permanent -> failed)
do
    local ds = deck.new()
    local cfg = baseConfig()
    local out = {}
    deck.handleDispatchOutput(
        ds, cfg, {}, okAdd, okAdd, out, termWithAnchor,
        json.encode({ spawn = {
            { task = "T-32", bot = "delta", directory = "/tmp/work" },
            { task = "T-33", bot = "delta", directory = "/tmp/work" },
            { task = "T-34", bot = "delta", directory = "/tmp/work" },
        } })
    )
    local res1 = {}
    deck.handleWorkerSpawnResult(ds, cfg, {}, 10, okAdd, okAdd, res1, { ok = false, error = { code = "rate_limited", message = "too many" } }, "T-32")
    assertEq(res1[1].command[9], "pending")
    local res2 = {}
    deck.handleWorkerSpawnResult(ds, cfg, {}, 10, okAdd, okAdd, res2, { ok = false, error = { code = "no_pane", message = "anchor closed" } }, "T-33")
    assertEq(res2[1].command[9], "pending")
    local res3 = {}
    deck.handleWorkerSpawnResult(ds, cfg, {}, 10, okAdd, okAdd, res3, { ok = false, error = { code = "out_of_scope", message = "window gone" } }, "T-34")
    assertEq(res3[1].command[9], "pending")

    local dsFail = deck.new()
    deck.handleDispatchOutput(
        dsFail, cfg, {}, okAdd, okAdd, {}, termWithAnchor,
        json.encode({ spawn = { { task = "T-35", bot = "delta", directory = "/tmp/work" } } })
    )
    local resFail = {}
    deck.handleWorkerSpawnResult(dsFail, cfg, {}, 10, okAdd, okAdd, resFail, { ok = false, error = { code = "spawn_failed", message = "exec error" } }, "T-35")
    assertEq(resFail[1].command, {
        "/opt/custom/fleetctl", "tasks", "worker", "T-35",
        "--release", "--bot", "delta", "--state", "failed",
        "--reason", "exec error", "--db", "/tmp/fleet.db",
    })
end

-- 9. Tracked worker panes: spawn records running + pane var + worker_panes.
-- Non-worker pane close emits zero exec. Worker pane close emits exited once.
do
    local ds = deck.new()
    local cfg = baseConfig()
    local panesMeta = {}
    local out = {}
    deck.handleDispatchOutput(
        ds, cfg, {}, okAdd, okAdd, out, termWithAnchor,
        json.encode({ spawn = { { task = "T-40", bot = "epsilon", directory = "/tmp/work", request = "Fix bug" } } })
    )
    local resOut = {}
    assertEq(deck.handleWorkerSpawnResult(ds, cfg, panesMeta, 10, okAdd, okAdd, resOut, { ok = true, data = { pane_id = 42 }, terminal = termWithAnchor }, "T-40"), true)
    assertEq(ds.worker_panes[42], true)
    assertEq(panesMeta[42].vars.agent_x_task, "T-40")
    local runExec = nil
    for _, eff in ipairs(resOut) do
        if eff.kind == "exec" then
            runExec = eff
        end
    end
    assertTrue(runExec ~= nil, "tab spawn must emit worker-rec exec")
    assertEq(runExec.name, "worker-rec:T-40")
    assertEq(runExec.command, {
        "/opt/custom/fleetctl", "tasks", "worker", "T-40",
        "--pane", "42", "--state", "running", "--db", "/tmp/fleet.db",
    })

    -- Table `ev.data.pane = { id = 4294967295 }` also extracts valid max quint32 pane ID.
    deck.handleDispatchOutput(
        ds, cfg, {}, okAdd, okAdd, {}, termWithAnchor,
        json.encode({ spawn = { { task = "T-41", bot = "epsilon", directory = "/tmp/work" } } })
    )
    local tablePaneOut = {}
    assertEq(deck.handleWorkerSpawnResult(ds, cfg, panesMeta, 10, okAdd, okAdd, tablePaneOut, { ok = true, data = { pane = { id = 4294967295 } }, terminal = termWithAnchor }, "T-41"), true)
    assertEq(ds.worker_panes[4294967295], true)

    -- Closing an unrelated pane emits zero exec.
    local closeOther = {}
    assertEq(deck.paneClosed(ds, 99, cfg, okAdd, closeOther), false)
    assertEq(#closeOther, 0)

    -- pruneWindows must NOT drop worker_panes before on_pane_closed runs.
    deck.pruneWindows(ds, { [1] = true }, { [10] = true })
    assertEq(ds.worker_panes[42], true)

    -- Closing the tracked worker pane emits exited and cleans up.
    local closeWorker = {}
    assertEq(deck.paneClosed(ds, 42, cfg, okAdd, closeWorker), true)
    assertEq(#closeWorker, 1)
    assertEq(closeWorker[1].name, "worker-rec:pane:42")
    assertEq(closeWorker[1].command, {
        "/opt/custom/fleetctl", "tasks", "worker",
        "--pane", "42", "--state", "exited", "--reason", "worker pane closed",
        "--db", "/tmp/fleet.db",
    })
    assertEq(closeWorker[1].opts.env, { NOCTI_FLEET_REFRESH = "0" })
    assertEq(ds.worker_panes[42], nil)

    local closeAgain = {}
    assertEq(deck.paneClosed(ds, 42, cfg, okAdd, closeAgain), false)
    assertEq(#closeAgain, 0)
end

-- 10. handlePanelOutput respects live terminal and task/spawn states.
-- tickWorkerPanes exits absent panes after 5 consecutive missing ticks.
do
    local ds = deck.new()
    local cfg = baseConfig({ dispatch_command = { "/opt/custom/fleetctl", "fleet", "dispatch-ready" } })
    local liveTerm = { panes = { { id = 50 }, { id = 54 } } }
    deck.handlePanelOutput(ds, json.encode({
        tasks = {
            { id = "T-50", state = "working", spawn_state = "running", worker_pane = 50 },
            { id = "T-51", state = "done", spawn_state = "running", worker_pane = 50 },
            { id = "T-52", state = "working", spawn_state = "exited", worker_pane = 52 },
            { id = "T-53", state = "open", spawn_state = "pending", worker_pane = 0 },
            { id = "T-54", state = "claimed", spawn_state = "running", worker_pane = 54 },
            { id = "T-55", state = "failed", spawn_state = "running", worker_pane = 55 },
            { id = "T-56", state = "cancelled", spawn_state = "running", worker_pane = 56 },
            { id = "T-57", state = "working", spawn_state = "running", worker_pane = 57 }, -- stale closed pane not in liveTerm
        },
    }), liveTerm)
    assertEq(ds.worker_panes[50], true)
    assertEq(ds.worker_panes[54], true)
    assertEq(ds.worker_panes[52], nil)
    assertEq(ds.worker_panes[55], nil)
    assertEq(ds.worker_panes[56], nil)
    assertEq(ds.worker_panes[57], nil)

    -- Absent pane 54 accumulates 4 misses without exiting, then resets when live again.
    local only50 = { panes = { { id = 50 } } }
    for tickIdx = 1, 4 do
        local tickOut = {}
        assertEq(deck.tickWorkerPanes(ds, only50, cfg, okAdd, tickOut), 0)
        assertEq(#tickOut, 0)
        assertEq(ds.worker_pane_missing[54], tickIdx)
    end
    assertEq(deck.tickWorkerPanes(ds, liveTerm, cfg, okAdd, {}), 0)
    assertEq(ds.worker_pane_missing[54], nil)

    -- 5 consecutive missing ticks trigger paneClosed once.
    local exitOut = {}
    for _ = 1, 4 do
        assertEq(deck.tickWorkerPanes(ds, only50, cfg, okAdd, exitOut), 0)
    end
    assertEq(#exitOut, 0)
    assertEq(deck.tickWorkerPanes(ds, only50, cfg, okAdd, exitOut), 1)
    assertEq(#exitOut, 1)
    assertEq(exitOut[1].command, {
        "/opt/custom/fleetctl", "tasks", "worker",
        "--pane", "54", "--state", "exited", "--reason", "worker pane closed",
    })
    assertEq(ds.worker_panes[54], nil)
    assertEq(ds.worker_pane_missing[54], nil)
end

-- 11. FIFO queue order, partial flush, dedupe, 32-op eviction, bounded retries, and dispatch deferral
do
    local ds = deck.new()
    local cfg = baseConfig()
    local panesMeta = {}
    local rejectAdd = function(_, _) return false end

    -- Spawn T-70 into pane 70, but block worker-rec:T-70 so it queues in pending_worker_ops.
    deck.handleDispatchOutput(
        ds, cfg, {}, okAdd, okAdd, {}, termWithAnchor,
        json.encode({ spawn = { { task = "T-70", bot = "alpha", directory = "/tmp/work" } } })
    )
    deck.handleWorkerSpawnResult(ds, cfg, panesMeta, 10, okAdd, rejectAdd, {}, { ok = true, data = { pane_id = 70 }, terminal = termWithAnchor }, "T-70")
    assertEq(#ds.pending_worker_ops, 1)
    assertEq(ds.pending_worker_ops[1].id, "worker-rec:T-70")

    -- While worker-rec:T-70 is still queued, closing pane 70 with a 1-slot budget flushes T-70 FIRST and queues pane:70 behind it!
    local budget = 1
    local limitedAdd = function(o, eff)
        if budget <= 0 then
            return false
        end
        budget -= 1
        table.insert(o, eff)
        return true
    end
    local fifoOut = {}
    deck.paneClosed(ds, 70, cfg, limitedAdd, fifoOut)
    assertEq(#fifoOut, 1)
    assertEq(fifoOut[1].name, "worker-rec:T-70", "older running op must flush before newer exited op")
    assertEq(#ds.pending_worker_ops, 1)
    assertEq(ds.pending_worker_ops[1].id, "worker-rec:pane:70")

    -- maybeRunDispatch must defer while worker ops are pending or in flight.
    local dispatchOut = {}
    deck.maybeRunDispatch(ds, cfg, {}, 100, function() return false end, okAdd, dispatchOut, true, false, termWithAnchor)
    assertEq(#dispatchOut, 0)

    -- Transient failure on worker-rec:T-70 requeues it (retries=1) and returns false.
    assertEq(deck.handleWorkerOpResult(ds, { request_id = "worker-rec:T-70", ok = false, error = { code = "busy" } }), false)
    assertEq(#ds.pending_worker_ops, 2)
    assertEq(ds.pending_worker_ops[2].id, "worker-rec:T-70")
    assertEq(ds.pending_worker_ops[2].retries, 1)

    -- Flush both, succeed on pane:70, fail T-70 twice more (2nd retry allowed, 3rd failure dropped).
    local flush2 = {}
    assertEq(deck.flushWorkerOps(ds, okAdd, flush2), 2)
    assertEq(deck.handleWorkerOpResult(ds, { request_id = "worker-rec:pane:70", ok = true }), true)
    assertEq(deck.handleWorkerOpResult(ds, { request_id = "worker-rec:T-70", ok = false, error = { code = "timeout" } }), false)
    assertEq(#ds.pending_worker_ops, 1)
    assertEq(ds.pending_worker_ops[1].retries, 2)
    assertEq(deck.flushWorkerOps(ds, okAdd, {}), 1)
    assertEq(deck.handleWorkerOpResult(ds, { request_id = "worker-rec:T-70", ok = false, error = { code = "rate_limited" } }), false)
    assertEq(#ds.pending_worker_ops, 0, "retry limit of 2 must stop requeueing")
    assertEq(deck.hasBusyWorkerOps(ds), false)

    -- Once worker ops settle, maybeRunDispatch runs normally.
    deck.maybeRunDispatch(ds, cfg, {}, 100, function() return false end, okAdd, dispatchOut, true, false, termWithAnchor)
    assertEq(#dispatchOut, 1)

    -- Non-transient failure drops immediately with zero retry.
    local dsPerm = deck.new()
    deck.handleDispatchOutput(
        dsPerm, cfg, {}, okAdd, okAdd, {}, termWithAnchor,
        json.encode({ spawn = { { task = "T-71", bot = "alpha", directory = "bad/dir" } } })
    )
    assertEq(deck.handleWorkerOpResult(dsPerm, { request_id = "worker-rec:T-71", ok = false, error = { code = "process_failed" } }), false)
    assertEq(#dsPerm.pending_worker_ops, 0)

    -- Dedupe by op.id and MaxPendingWorkerOps (32) eviction.
    local dsCap = deck.new()
    for i = 1, 35 do
        local tid = "T-" .. tostring(100 + i)
        deck.handleDispatchOutput(
            dsCap, cfg, {}, rejectAdd, rejectAdd, {}, termWithAnchor,
            json.encode({ spawn = { { task = tid, bot = "alpha", directory = "rel" } } })
        )
    end
    assertEq(#dsCap.pending_worker_ops, 32)
    assertEq(dsCap.pending_worker_ops[1].id, "worker-rec:T-104")
    assertEq(dsCap.pending_worker_ops[32].id, "worker-rec:T-135")
    -- Re-queuing existing op ID replaces in place without growing.
    deck.handleDispatchOutput(
        dsCap, cfg, {}, rejectAdd, rejectAdd, {}, termWithAnchor,
        json.encode({ spawn = { { task = "T-135", bot = "alpha", directory = "rel" } } })
    )
    assertEq(#dsCap.pending_worker_ops, 32)
end

-- 12. maybeRunDispatch forwards --live-panes for `fleet dispatch-ready` only (including options before verb and `--` guard)
do
    local cfg = baseConfig()
    local term = { panes = { { id = 9 }, { id = 2 }, { id = 9 }, { id = 5 }, { id = 0 }, { id = -1 } } }
    local out = {}
    deck.maybeRunDispatch(deck.new(), cfg, {}, 100, function() return false end, okAdd, out, true, false, term)
    assertEq(out[1].command, {
        "/opt/custom/fleetctl", "fleet", "dispatch-ready", "--db", "/tmp/fleet.db",
        "--live-panes", "2,5,9",
    })

    -- Options before `dispatch-ready` still append `--live-panes`.
    local outBefore = {}
    local cfgBefore = baseConfig({
        dispatch_command = { "/opt/custom/fleetctl", "fleet", "--db", "/tmp/fleet.db", "--root", "/work", "dispatch-ready" },
    })
    deck.maybeRunDispatch(deck.new(), cfgBefore, {}, 100, function() return false end, okAdd, outBefore, true, false, term)
    assertEq(outBefore[1].command, {
        "/opt/custom/fleetctl", "fleet", "--db", "/tmp/fleet.db", "--root", "/work", "dispatch-ready",
        "--live-panes", "2,5,9",
    })

    -- Already has `--live-panes` or `--live-panes=...` -> do not duplicate.
    local outExisting = {}
    local cfgExisting = baseConfig({
        dispatch_command = { "/opt/custom/fleetctl", "fleet", "dispatch-ready", "--live-panes", "7,8" },
    })
    deck.maybeRunDispatch(deck.new(), cfgExisting, {}, 100, function() return false end, okAdd, outExisting, true, false, term)
    assertEq(outExisting[1].command, { "/opt/custom/fleetctl", "fleet", "dispatch-ready", "--live-panes", "7,8" })

    local outEq = {}
    local cfgEq = baseConfig({
        dispatch_command = { "/opt/custom/fleetctl", "fleet", "dispatch-ready", "--live-panes=7,8" },
    })
    deck.maybeRunDispatch(deck.new(), cfgEq, {}, 100, function() return false end, okAdd, outEq, true, false, term)
    assertEq(outEq[1].command, { "/opt/custom/fleetctl", "fleet", "dispatch-ready", "--live-panes=7,8" })

    -- `--` sentinel prevents appending `--live-panes`.
    local outDash = {}
    local cfgDash = baseConfig({
        dispatch_command = { "/opt/custom/fleetctl", "fleet", "dispatch-ready", "--", "extra" },
    })
    deck.maybeRunDispatch(deck.new(), cfgDash, {}, 100, function() return false end, okAdd, outDash, true, false, term)
    assertEq(outDash[1].command, { "/opt/custom/fleetctl", "fleet", "dispatch-ready", "--", "extra" })

    -- Arbitrary custom dispatch command -> do not inject `--live-panes`.
    local outCustom = {}
    local cfgCustom = baseConfig({ dispatch_command = { "python3", "/custom/dispatch.py" } })
    deck.maybeRunDispatch(deck.new(), cfgCustom, {}, 100, function() return false end, okAdd, outCustom, true, false, term)
    assertEq(outCustom[1].command, { "python3", "/custom/dispatch.py" })

    -- Empty panes -> do not append `--live-panes`.
    local outEmpty = {}
    deck.maybeRunDispatch(deck.new(), cfg, {}, 100, function() return false end, okAdd, outEmpty, true, false, { panes = {} })
    assertEq(outEmpty[1].command, { "/opt/custom/fleetctl", "fleet", "dispatch-ready", "--db", "/tmp/fleet.db" })
end

-- 13. Detached spawn without anchor pane, ev.data.name preference, --db=FILE, and detached failure release
do
    local ds = deck.new()
    local cfg = baseConfig({
        auto_spawn_open = "detached",
        dispatch_command = { "/opt/custom/fleetctl", "fleet", "dispatch-ready", "--db=/tmp/eq.db" },
    })
    local out = {}
    -- Detached mode needs no anchor pane.
    assertEq(deck.handleDispatchOutput(
        ds, cfg, {}, okAdd, okAdd, out, { active_pane = 0, panes = {} },
        json.encode({ spawn = {
            { task = "T-60", bot = "zeta", directory = "/tmp/work" },
            { task = "T-62", bot = "zeta", directory = "/tmp/work" },
        } })
    ), true)
    assertEq(#out, 2)

    local resOut = {}
    assertEq(deck.handleWorkerSpawnResult(ds, cfg, {}, 10, okAdd, okAdd, resOut, { ok = true, data = { name = "host-assigned-sess" }, terminal = termWithAnchor }, "T-60"), true)
    assertEq(next(ds.worker_panes), nil)
    local recExec = nil
    for _, eff in ipairs(resOut) do
        if eff.kind == "exec" then
            recExec = eff
        end
    end
    assertTrue(recExec ~= nil)
    assertEq(recExec.command, {
        "/opt/custom/fleetctl", "tasks", "worker", "T-60",
        "--session", "host-assigned-sess", "--state", "running", "--db", "/tmp/eq.db",
    })
    assertEq(recExec.opts.env, { NOCTI_FLEET_REFRESH = "0" })

    -- Detached spawn failure releases lease.
    local failOut = {}
    assertEq(deck.handleWorkerSpawnResult(ds, cfg, {}, 10, okAdd, okAdd, failOut, { ok = false, error = { code = "spawn_failed" } }, "T-62"), false)
    assertEq(failOut[1].command, {
        "/opt/custom/fleetctl", "tasks", "worker", "T-62",
        "--release", "--bot", "zeta", "--state", "failed",
        "--reason", "worker session launch failed", "--db", "/tmp/eq.db",
    })

    local ds2 = deck.new()
    local fullAdd = function(_, _) return false end
    assertEq(deck.handleDispatchOutput(
        ds2, cfg, {}, fullAdd, fullAdd, {}, termWithAnchor,
        json.encode({ spawn = { { task = "T-61", bot = "zeta", directory = "/tmp/work" } } })
    ), false)
    assertEq(#ds2.pending_worker_ops, 1)
    assertEq(ds2.pending_worker_ops[1].argv, {
        "/opt/custom/fleetctl", "tasks", "worker", "T-61",
        "--release", "--bot", "zeta", "--state", "pending",
        "--reason", "worker spawn effect queue full", "--db", "/tmp/eq.db",
    })
end

-- 14. Full init.luau end-to-end: non-worker close emits zero exec.
-- Tracked worker close emits exited. Auto-spawn off releases in-flight dispatch leases.
do
    local initScript = require("init")
    local mockTheme = { foreground = "#fff", background = "#000", palette = {}, roles = {}, states = {} }
    local loadTerm = {
        active_pane = 7,
        panes = { { id = 7, window = 1, cwd = "/tmp", focused = true }, { id = 8, window = 1, cwd = "/tmp", focused = false } },
        windows = { { id = 1, active_pane = 7, theme = mockTheme } },
    }
    local loadOut = initScript.on_load({
        config = baseConfig({
            sidebar = false, inspector = false, topbar = false, footer = false,
            pane_headers = false, git = false, ports = false, subagent_scan = false,
        }),
        terminal = loadTerm,
        home = "/tmp",
    }) or {}
    local dispatchReqId = nil
    for _, eff in ipairs(loadOut) do
        if eff.kind == "exec" and type(eff.name) == "string" and string.sub(eff.name, 1, 13) == "dispatch-cmd:" then
            dispatchReqId = eff.name
        end
    end
    assertTrue(dispatchReqId ~= nil, "on_load should queue dispatch-cmd")

    -- Simulate panel turning auto-spawn off while dispatch-cmd is in flight.
    local panelReqId = nil
    for _, eff in ipairs(loadOut) do
        if eff.kind == "exec" and type(eff.name) == "string" and string.sub(eff.name, 1, 10) == "panel-cmd:" then
            panelReqId = eff.name
        end
    end
    assertTrue(panelReqId ~= nil)
    initScript.on_result({
        request_id = panelReqId,
        ok = true,
        data = { stdout = json.encode({ settings = { ["auto-spawn"] = "off" } }) },
        terminal = loadTerm,
    })
    local releaseOut = initScript.on_result({
        request_id = dispatchReqId,
        ok = true,
        data = { stdout = json.encode({ spawn = { { task = "T-88", bot = "omega", directory = "/tmp/work" } } }) },
        terminal = loadTerm,
    }) or {}
    local relExec = nil
    for _, eff in ipairs(releaseOut) do
        if eff.kind == "exec" and eff.name == "worker-rec:T-88" then
            relExec = eff
        end
    end
    assertTrue(relExec ~= nil, "in-flight dispatch after auto-spawn off must release lease")
    assertEq(relExec.command, {
        "/opt/custom/fleetctl", "tasks", "worker", "T-88",
        "--release", "--bot", "omega", "--state", "pending",
        "--reason", "auto-spawn disabled", "--db", "/tmp/fleet.db",
    })

    -- Settle worker-rec:T-88.
    initScript.on_result({ request_id = "worker-rec:T-88", ok = true, data = {}, terminal = loadTerm })

    -- Closing ordinary pane 8 emits zero exec effects.
    local outNormal = initScript.on_pane_closed({
        pane = { id = 8, window = 1 },
        terminal = { active_pane = 7, panes = { { id = 7, window = 1, cwd = "/tmp", focused = true } }, windows = { { id = 1, theme = mockTheme } } },
    }) or {}
    for _, eff in ipairs(outNormal) do
        assertTrue(eff.kind ~= "exec", "non-worker pane close must not emit exec")
    end

    -- Marking pane 7 as a worker via agent_x_task, then closing it emits exited.
    initScript.on_user_var({
        pane = { id = 7, window = 1, cwd = "/tmp", focused = true },
        name = "agent_x_task",
        value = "T-77",
        terminal = loadTerm,
    })
    local outWorker = initScript.on_pane_closed({
        pane = { id = 7, window = 1 },
        terminal = { active_pane = 0, panes = {}, windows = {} },
    }) or {}
    local exitExec = nil
    for _, eff in ipairs(outWorker) do
        if eff.kind == "exec" and eff.name == "worker-rec:pane:7" then
            exitExec = eff
        end
    end
    assertTrue(exitExec ~= nil, "tracked worker pane close must emit worker-rec:pane:7")
    assertEq(exitExec.command, {
        "/opt/custom/fleetctl", "tasks", "worker",
        "--pane", "7", "--state", "exited", "--reason", "worker pane closed",
        "--db", "/tmp/fleet.db",
    })
end

print("LUAU_OK")
"""


class WorkerLeaseContractTests(unittest.TestCase):
    def setUp(self):
        self.deck_src = (ROOT / "deck.luau").read_text(encoding="utf-8")
        self.init_src = (ROOT / "init.luau").read_text(encoding="utf-8")

    def test_no_hardcoded_bot_binary_in_deck_or_init(self):
        # afterglow-agent-fleet derives the dispatcher binary generically from
        # dispatch_command while honoring the existing NOCTI_* worker env vars.
        bot_literal = re.compile(r"""['"](?:nocti|aster|phee|tavi|vesper)['"]""", re.IGNORECASE)
        for name, src in (("deck.luau", self.deck_src), ("init.luau", self.init_src)):
            self.assertNotRegex(
                src,
                bot_literal,
                f"{name} must derive the binary generically from dispatch_command and never hardcode a bot literal",
            )
        fn = extract_function(self.deck_src, "local function dispatchWorkerTarget(")
        self.assertIn("extMod.argv(config.dispatch_command)", fn)
        self.assertIn('"--db"', fn)
        self.assertIn('"--db="', fn)
        self.assertIn("return argv[1], dbPath", fn)

    def test_spawn_task_worker_releases_lease_on_every_early_return_path(self):
        fn = extract_function(self.deck_src, "local function spawnTaskWorker(")
        self.assertIn('releaseSpawnLease(ds, config, addWorker, out, taskId, leasedBot, "failed", "invalid worker directory")', fn)
        self.assertIn('releaseSpawnLease(ds, config, addWorker, out, taskId, leasedBot, "pending", "no anchor pane for worker tab")', fn)
        self.assertIn('releaseSpawnLease(ds, config, addWorker, out, taskId, leasedBot, "failed", reason)', fn)
        self.assertIn('releaseSpawnLease(ds, config, addWorker, out, taskId, leasedBot, "failed", "preset cannot launch in a detached session")', fn)
        # Both detached and tab add(...) == false paths release as pending.
        self.assertEqual(
            fn.count('releaseSpawnLease(ds, config, addWorker, out, taskId, leasedBot, "pending", "worker spawn effect queue full")'),
            2,
        )
        # Detached mode skips the anchor pane check.
        self.assertIn("if not detached then", fn)
        # Excess items beyond MaxLaunchPerDispatch also release as pending.
        dispatch_fn = extract_function(self.deck_src, "function M.handleDispatchOutput(")
        self.assertIn("exceeded per-dispatch launch cap", dispatch_fn)
        self.assertIn("releaseSpawnLease(", dispatch_fn)
        # In-flight dispatch output after auto-spawn off releases leases.
        self.assertIn("function M.releaseDispatchOutput(", self.deck_src)
        self.assertIn("deckMod.releaseDispatchOutput(", self.init_src)

    def test_release_spawn_lease_uses_release_bot_state_reason_db_env_and_fifo_retries(self):
        fn = extract_function(self.deck_src, "local function releaseSpawnLease(")
        self.assertIn('"--release"', fn)
        self.assertIn('"--bot"', fn)
        self.assertIn('"--state"', fn)
        self.assertIn('"--reason"', fn)
        self.assertIn("buildWorkerArgv(dispatchBin, dbPath, tail)", fn)
        self.assertIn('enqueueWorkerOp(ds, addWorker, out, "worker-rec:" .. taskId, argv)', fn)
        self.assertIn('NOCTI_FLEET_REFRESH = "0"', self.deck_src)

        build_fn = extract_function(self.deck_src, "local function buildWorkerArgv(")
        self.assertIn('"tasks", "worker"', build_fn)
        self.assertIn('"--db"', build_fn)

        # Worker ops use budget-aware addWorker, flush before background pollers,
        # retry transient failures up to MaxWorkerOpRetries, and defer dispatch.
        self.assertIn("local function addWorker(", self.init_src)
        self.assertIn("function M.flushWorkerOps(", self.deck_src)
        self.assertIn("function M.handleWorkerOpResult(", self.deck_src)
        self.assertIn("function M.hasBusyWorkerOps(", self.deck_src)
        self.assertIn("deckMod.flushWorkerOps(ds, addWorker, out)", self.init_src)
        self.assertIn("deckMod.handleWorkerOpResult(ds, ev)", self.init_src)
        self.assertIn("if flushedWorkerOps == 0 and not deckMod.hasBusyWorkerOps(ds) then", self.init_src)

    def test_handle_worker_spawn_result_handles_nil_pane_id_and_failure_without_double_release(self):
        fn = extract_function(self.deck_src, "function M.handleWorkerSpawnResult(")
        self.assertIn("local entry = ds.pending_workers[taskId]", fn)
        self.assertIn("ds.pending_workers[taskId] = nil", fn)
        self.assertIn("type(ev.data) == \"table\"", fn)
        self.assertIn("positiveInt(data.pane_id)", fn)
        self.assertIn("positiveInt(data.pane.id)", fn)
        self.assertIn("ds.worker_panes[newPaneId] = true", fn)
        self.assertIn('releaseSpawnLease(ds, config, addWorker, out, taskId, entry.leased_bot, "failed", "worker pane id missing")', fn)
        self.assertIn("releaseSpawnLease(ds, config, addWorker, out, taskId, entry.leased_bot, nextState, reason)", fn)
        for code in ("rate_limited", "busy", "cancelled", "canceled", "no_pane", "out_of_scope"):
            self.assertIn(f'code == "{code}"', fn)

    def test_pane_closed_and_tick_reconciliation_do_not_race_prune_windows(self):
        panel_fn = extract_function(self.deck_src, "function M.handlePanelOutput(")
        self.assertIn("positiveInt(task.worker_pane)", panel_fn)
        self.assertIn("ds.worker_panes[wp] = true", panel_fn)
        self.assertIn("livePane == nil or livePane[wp] == true", panel_fn)
        self.assertIn('spawnState ~= "exited"', panel_fn)

        prune_fn = extract_function(self.deck_src, "function M.pruneWindows(")
        self.assertNotIn("ds.worker_panes[pid] = nil", prune_fn)
        self.assertIn("ds.worker_pane_missing", prune_fn)

        tick_fn = extract_function(self.deck_src, "function M.tickWorkerPanes(")
        self.assertIn("MissingWorkerPaneTicks", tick_fn)
        self.assertIn("M.paneClosed(ds, pid, config, addWorker, out)", tick_fn)
        self.assertIn("deckMod.tickWorkerPanes(ds, ev.terminal, config, addWorker, out)", self.init_src)

        closed_fn = extract_function(self.deck_src, "function M.paneClosed(")
        self.assertIn("local validPaneId = positiveInt(paneId)", closed_fn)
        self.assertIn("local wasWorker = validPaneId ~= nil and ds.worker_panes[validPaneId] == true", closed_fn)
        self.assertIn("ds.worker_panes[validPaneId] = nil", closed_fn)
        self.assertIn("ds.worker_pane_missing[validPaneId] = nil", closed_fn)
        self.assertIn("if not wasWorker or not config or not addWorker or not out then", closed_fn)
        self.assertIn('"--pane"', closed_fn)
        self.assertIn('"--state"', closed_fn)
        self.assertIn('"exited"', closed_fn)
        self.assertIn('"worker pane closed"', closed_fn)

        init_closed = extract_function(self.init_src, "function script.on_pane_closed(")
        self.assertIn("deckMod.paneClosed(ds, id, config, addWorker, out)", init_closed)
        self.assertIn("deckMod.trackWorkerPane(ds, id)", init_closed)

    def test_live_panes_forwarded_only_for_fleet_dispatch_ready_and_all_init_call_sites_pass_terminal(self):
        fn = extract_function(self.deck_src, "local function buildDispatchArgv(")
        self.assertIn('execArgv[2] ~= "fleet"', fn)
        self.assertIn('arg == "--"', fn)
        self.assertIn('subcmd ~= "dispatch-ready"', fn)
        self.assertIn('"--live-panes"', fn)
        self.assertIn("table.sort(ids)", fn)

        # Every call site in init.luau passes its terminal snapshot.
        dispatch_calls = find_call_args(self.init_src, "deckMod.maybeRunDispatch")
        self.assertGreaterEqual(len(dispatch_calls), 5)
        for args in dispatch_calls:
            self.assertEqual(len(args), 10, f"maybeRunDispatch call missing terminal arg: {args}")
            self.assertIn(args[9], {"ev.terminal", "fresh"})

        watch_calls = find_call_args(self.init_src, "deckMod.onWatchChanged")
        self.assertGreaterEqual(len(watch_calls), 1)
        for args in watch_calls:
            self.assertEqual(len(args), 8, f"onWatchChanged call missing terminal arg: {args}")
            self.assertEqual(args[7], "ev.terminal")

    def test_top_level_local_limits(self):
        init_locals = [ln for ln in self.init_src.splitlines() if re.match(r"^local\b", ln)]
        deck_locals = [ln for ln in self.deck_src.splitlines() if re.match(r"^local\b", ln)]
        self.assertLess(len(init_locals), 180)
        self.assertLess(len(deck_locals), 180)

    def test_luau_vm_behavior_when_runner_available(self):
        """Executes LUAU_BEHAVIOR_SUITE when LUAU_RUNNER_BIN names a harness with ABI `<pkg_root> <script_path>`."""
        runner = os.environ.get("LUAU_RUNNER_BIN", "").strip()
        if not runner:
            self.skipTest("LUAU_RUNNER_BIN is not set")
        if not (os.path.isfile(runner) and os.access(runner, os.X_OK)):
            self.fail(f"LUAU_RUNNER_BIN is not an executable file: {runner}")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script_path = tmp_path / "run_worker_leases.luau"
            script_path.write_text(LUAU_BEHAVIOR_SUITE, encoding="utf-8")
            env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "HOME": str(tmp_path),
                "XDG_CONFIG_HOME": str(tmp_path / "config"),
                "XDG_RUNTIME_DIR": str(tmp_path / "runtime"),
                "XDG_STATE_HOME": str(tmp_path / "state"),
            }
            if os.environ.get("LD_LIBRARY_PATH"):
                env["LD_LIBRARY_PATH"] = os.environ["LD_LIBRARY_PATH"]
            proc = subprocess.run(
                [runner, str(ROOT), str(script_path)],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"Luau runner failed:\nstdout={proc.stdout}\nstderr={proc.stderr}")
            self.assertIn("LUAU_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
