-- SPDX-FileCopyrightText: 2026 Phosphor Works Team
-- SPDX-License-Identifier: GPL-3.0-or-later

-- The triage key mode, which goes through the panes that need attention, and
-- the interactive Git diff and review overlay.
local st = require("state")
local gitMod = require("git")
local reqMod = require("requests")

local M = {}

export type TriageState = {
    active: boolean,
    return_pane: number?,
    current_pane: number?,
    window_id: number?,
    -- Whether the user started triage: with a key, the palette, a menu or a click.
    by_user: boolean,
}

export type DiffOptions = {
    script_path: string?,
    mode: string?, -- "working" | "staged" | "branch"
    file: string?,
    base: string?,
    side_by_side: boolean?,
    submit_mode: string?, -- "ask" | "submit" | "paste"
    pane_label: string?,
}

M.LABEL = "Triage · Enter Focus · y/n Reply · v Diff · Tab Next · Esc Back"

function M.new(): TriageState
    return {
        active = false,
        return_pane = nil,
        current_pane = nil,
        window_id = nil,
        by_user = false,
    }
end

function M.reset(triage: TriageState)
    triage.active = false
    triage.return_pane = nil
    triage.current_pane = nil
    triage.window_id = nil
    triage.by_user = false
end

-- Why the Git commands of the fleet cannot run for the pane, or nil. They run
-- on this computer: the directory of a pane on another host, or of another
-- user, is not a directory here.
function M.localDirectoryProblem(pane: any): string?
    if not pane then
        return "The pane is gone"
    end
    if (pane.context or "") ~= "" or (pane.session_host or "") ~= "" then
        return "The pane runs on another host or as another user"
    end
    if type(pane.cwd) ~= "string" or string.sub(pane.cwd, 1, 1) ~= "/" then
        return "The directory of the pane is not known"
    end
    return nil
end

-- Builds the overlay effect for the interactive diff and review TUI (falling
-- back to delta/less when the bundled Python helper is absent).
function M.diffOverlay(pane: any, opts: DiffOptions?): (any?, string?)
    local problem = M.localDirectoryProblem(pane)
    if problem then
        return nil, problem
    end
    local o = opts or {}
    local scriptPath = o.script_path
    local wide = (pane.cols or 100) >= 100
    local popupW = wide and "94%" or "100%"
    local popupH = wide and "90%" or "100%"

    if type(scriptPath) == "string" and scriptPath ~= "" then
        local argv: { string } = { "python3", "-I", scriptPath, "--cwd", pane.cwd }
        if type(o.mode) == "string" and (o.mode == "working" or o.mode == "staged" or o.mode == "branch") then
            table.insert(argv, "--mode")
            table.insert(argv, o.mode)
        end
        if type(o.file) == "string" and o.file ~= "" then
            table.insert(argv, "--file")
            table.insert(argv, o.file)
        end
        if type(o.base) == "string" and o.base ~= "" then
            table.insert(argv, "--base")
            table.insert(argv, o.base)
        end
        if o.side_by_side == true then
            table.insert(argv, "--side-by-side")
        end
        if type(o.submit_mode) == "string" and (o.submit_mode == "ask" or o.submit_mode == "submit" or o.submit_mode == "paste") then
            table.insert(argv, "--submit-mode")
            table.insert(argv, o.submit_mode)
        end
        if type(o.pane_label) == "string" and o.pane_label ~= "" then
            table.insert(argv, "--pane-label")
            table.insert(argv, st.truncate(o.pane_label, 40))
        end
        local title = "Diff Review · " .. st.truncate(o.file and o.file ~= "" and st.basename(o.file) or st.basename(pane.cwd), 44)
        return afterglow.overlay(pane, argv, {
            cwd = pane.cwd,
            title = title,
            width = popupW,
            height = popupH,
            position = "center",
            border = true,
            capture = "file",
        }),
            nil
    end

    -- Fallback when the bundled diff_review.py asset is unavailable.
    local shCmd = "if command -v delta >/dev/null 2>&1; then git diff --no-ext-diff --no-textconv --color=always | delta --paging=always; "
        .. "else git diff --no-ext-diff --no-textconv --color=always | less -R; fi"
    return afterglow.overlay(pane, { "sh", "-c", shCmd }, {
        cwd = pane.cwd,
        title = "Git diff · " .. st.truncate(st.basename(pane.cwd), 48),
        width = "85%",
        height = "80%",
        position = "center",
        border = true,
        capture = "none",
    }),
        nil
end

-- Applies the structured result emitted by diff_review.py (such as sending
-- inline review comments back to the agent pane).
function M.applyDiffResult(paneId: number, rawStdout: string?, terminal: any): ({ any }, string?)
    local parsed = gitMod.parseDiffResult(rawStdout)
    if not parsed then
        return {}, nil
    end
    local target = afterglow.panes(terminal, "pane", paneId)[1]
    if not target then
        return {}, nil
    end
    if parsed.action == "send_review" and parsed.prompt ~= "" then
        local payload = parsed.submit and (parsed.prompt .. "\n") or parsed.prompt
        local n = parsed.count > 0 and parsed.count or 1
        local verb = parsed.submit and "Sent" or "Pasted"
        return {
            afterglow.focus(target),
            afterglow.send_text(target, payload),
            afterglow.notify(
                "Agent Fleet",
                string.format("%s %d review comment%s to agent", verb, n, n == 1 and "" or "s"),
                target
            ),
        },
            nil
    elseif parsed.action == "open_pr" then
        return {}, "open_pr"
    end
    return {}, nil
end

-- Focuses the next pane that needs attention. With @p enterKeyMode, or while
-- triage runs, the key mode goes to the window of that pane.
-- Returns the effects, and whether a pane was chosen.
function M.jumpNext(
    triage: TriageState,
    terminal: any,
    panesMeta: { [number]: st.PaneMeta },
    enterKeyMode: boolean,
    excludeIds: { [number]: boolean }?
): ({ any }, boolean)
    local queue = st.attentionQueue(terminal, panesMeta, excludeIds)
    if #queue == 0 then
        local target = terminal.active_pane ~= 0 and terminal.active_pane or nil
        if target then
            return { afterglow.notify("Agent Fleet", "No agent needs attention", target) }, false
        end
        return {}, false
    end

    local chosen = queue[1].pane
    if #queue > 1 and chosen.id == terminal.active_pane then
        chosen = queue[2].pane
    end

    if not triage.active and terminal.active_pane ~= 0 then
        triage.return_pane = terminal.active_pane
    end
    local moved = triage.active and triage.window_id ~= chosen.window
    triage.current_pane = chosen.id
    triage.window_id = chosen.window

    local effects = { afterglow.focus(chosen) }
    if enterKeyMode or moved then
        triage.active = true
        table.insert(effects, afterglow.key_mode(chosen, M.LABEL))
    end
    return effects, true
end

local function backToStart(triage: TriageState, terminal: any, effects: { any })
    if triage.return_pane and triage.return_pane ~= triage.current_pane then
        local back = afterglow.panes(terminal, "pane", triage.return_pane)[1]
        if back then
            table.insert(effects, afterglow.focus(back))
        end
    end
end

-- What an answer does to the state of the pane, until the agent reports again.
function M.markAnswered(meta: st.PaneMeta, nextState: st.AgentState, note: string, subId: string?)
    if subId then
        local sub = meta.subagents[subId]
        if sub and sub.state == "blocked" then
            sub.state = "working"
        end
        return
    end
    meta.state = nextState
    meta.source = "agent"
    meta.unread = false
    meta.text = note
end

-- Answers the prompt of the pane that triage shows, when that pane waits for
-- it. A request of the pane takes the answer through its run, and nothing is
-- typed. With no request, the answer types @p text. A question takes no yes
-- or no: the answer is a notice, and the second value is true, so that triage
-- stays on the pane. Returns nil for another pane.
local function answer(
    triage: TriageState,
    ev: any,
    panesMeta: { [number]: st.PaneMeta },
    requests: reqMod.Store,
    tick: number,
    allow: boolean,
    text: string,
    nextState: st.AgentState,
    note: string
): ({ any }?, boolean, string?)
    local paneId = ev.pane and ev.pane.id
    local meta = paneId and panesMeta[paneId]
    if not paneId or paneId ~= triage.current_pane then
        return nil, false
    end
    -- Triage that a program started, or that a press of an accessibility client changed, answers nothing and
    -- types nothing. A held key answers nothing.
    if not triage.by_user or ev["repeat"] then
        if ev["repeat"] then
            return {}, true
        end
        return { afterglow.notify("Agent Fleet", "This triage answers nothing. A program or an accessibility client started or changed it. Start triage again with its key or from the palette", ev.pane) }, true
    end
    local req = reqMod.forPane(requests, paneId)[1]
    -- The first request of the pane is the one that its header shows.
    if req and req.kind == "permission" then
        if allow then
            -- A key never allows a request: the header of the pane can cut the call, and the user
            -- allows only a call that shows whole. The tab shows it, with its buttons.
            -- A request that holds the dialog of its agent back has no dialog in the pane yet.
            local where = req.holds and "Allow the request in the Needs you tab" or "Allow the request in the Needs you tab or in the pane"
            return { afterglow.notify("Agent Fleet", where, ev.pane) }, true, "needs"
        end
        -- The rows that this answer moves in the tab are the user's own move.
        reqMod.touch(requests, tick)
        reqMod.resolve(req, allow and "allow" or "deny", "answered in triage")
        if meta then
            M.markAnswered(meta, nextState, note, req.sub_id)
        end
        return {}, false
    end
    if req then
        return { afterglow.notify("Agent Fleet", "Answer the question in the Needs you tab or in the pane", ev.pane) }, true
    end
    if reqMod.endedJustNow(requests, paneId, tick) then
        -- A request ended a moment ago. The key was for it, and not for the dialog that the pane shows in its place.
        return { afterglow.notify("Agent Fleet", "The request ended. Nothing was typed. Press again", ev.pane) }, true
    end
    if st.effectiveState(meta) ~= "blocked" then
        return nil, false
    end
    meta.state = nextState
    meta.source = "agent"
    meta.unread = false
    meta.text = note
    for _, sid in ipairs(meta.subagent_order) do
        local sub = meta.subagents[sid]
        if sub and sub.state == "blocked" then
            sub.state = "working"
        end
    end
    return { afterglow.send_text(ev.pane, text) }, false
end

-- Returns the effects of a key, whether triage took it, and an optional
-- follow-up action ("diff") for init.luau to run after ending the key mode.
function M.handleKey(
    triage: TriageState,
    ev: any,
    panesMeta: { [number]: st.PaneMeta },
    config: any,
    requests: reqMod.Store,
    tick: number,
    excludeIds: { [number]: boolean }?
): ({ any }, boolean, string?)
    local key = ev.key
    local noMods = not ev.ctrl and not ev.alt and not ev.meta

    if key == "Escape" or (noMods and (key == "q" or key == "Q")) then
        local effects = { afterglow.end_key_mode() }
        backToStart(triage, ev.terminal, effects)
        M.reset(triage)
        return effects, true, nil
    end

    if noMods and (key == "Enter" or key == "Space") then
        M.reset(triage)
        return { afterglow.end_key_mode() }, true, nil
    end

    if noMods and (key == "Tab" or key == "j" or key == "Down") then
        local effects = M.jumpNext(triage, ev.terminal, panesMeta, false, excludeIds)
        return effects, true, nil
    end

    if noMods and (key == "y" or key == "Y") then
        local effects, stay, followUp = answer(triage, ev, panesMeta, requests, tick, true, config.approve_text, "working", "Approved")
        if not effects then
            return {}, true, nil
        end
        if stay then
            return effects, true, followUp
        end
        if #st.attentionQueue(ev.terminal, panesMeta, excludeIds) > 0 then
            for _, eff in ipairs(M.jumpNext(triage, ev.terminal, panesMeta, false, excludeIds)) do
                table.insert(effects, eff)
            end
        else
            M.reset(triage)
            table.insert(effects, afterglow.end_key_mode())
        end
        return effects, true, nil
    end

    if noMods and (key == "n" or key == "N") then
        local effects, stay = answer(triage, ev, panesMeta, requests, tick, false, config.deny_text, "idle", "Denied")
        if not effects then
            return {}, true, nil
        end
        if stay then
            return effects, true, nil
        end
        M.reset(triage)
        table.insert(effects, afterglow.end_key_mode())
        return effects, true, nil
    end

    if noMods and (key == "d" or key == "D" or key == "v" or key == "V") then
        M.reset(triage)
        return { afterglow.end_key_mode() }, true, "diff"
    end

    return {}, false, nil
end

return M
