-- SPDX-FileCopyrightText: 2026 Phosphor Works Team
-- SPDX-License-Identifier: GPL-3.0-or-later

-- Starts one or more coding agents in splits, tabs or detached mux sessions,
-- in the current directory, an existing worktree or fresh Git worktrees.
-- Supports first-class agy, PATH auto-detection, user-configured presets and
-- Orca-style parallel worktree fan-out.
local st = require("state")
local triageMod = require("triage")
local wtMod = require("worktree")
local extMod = require("external")

local M = {}

M.MaxEnv = 16
M.CheckTimeoutMs = 10000
M.CheckMaxBytes = 65536
local checks = 0

export type Harness = {
    id: string,
    title: string,
    argv: { string },
    bin: string?,
    prompt_flag: string?, -- nil = no CLI prompt arg, "" = positional arg, "-i" = flag before prompt
    env: { [string]: string }?, -- variables of the agent and of the check
    cwd: string?, -- the directory of the preset: absolute, "~" or "~/..."
    check: { string }?, -- a command that must end with status 0 before the agent starts
    open: string?, -- the default place: a place ID of PLACES
    problem: string?, -- why the preset cannot start: a field that breaks a rule
}

export type Spawned = {
    pane_id: number?,
    session: string?,
    label: string,
    working: boolean,
    notice: string?, -- what the check of the preset printed
}

-- The values of `open` of a preset, and the place that each one names.
local OPEN_PLACE: { [string]: string } = { split = "split-right", tab = "new-tab", detached = "mux-detach" }

-- Reads the fields env, cwd, check and open of a preset into @p harness. A
-- field that breaks a rule sets `problem`: the preset then starts nothing,
-- so that a preset never runs without its check or its environment.
local function readLaunchFields(harness: Harness, raw: any)
    if raw.env ~= nil then
        local env: { [string]: string } = {}
        local count = 0
        local ok = type(raw.env) == "table"
        if ok then
            for name, value in pairs(raw.env) do
                count += 1
                if
                    type(name) ~= "string"
                    or not string.match(name, "^[%a_][%w_]*$")
                    or #name > 64
                    or type(value) ~= "string"
                    or #value > 4096
                    or string.find(value, "\0", 1, true)
                then
                    ok = false
                    break
                end
                env[name] = value
            end
        end
        if not ok or count > M.MaxEnv then
            harness.problem = "env is not a map of at most 16 variable names to texts"
            return
        end
        harness.env = env
    end
    if raw.cwd ~= nil then
        local cwd = raw.cwd
        local ok = type(cwd) == "string" and #cwd <= 4096 and not string.find(cwd, "%c")
        if ok and not (cwd == "~" or string.sub(cwd, 1, 2) == "~/" or string.sub(cwd, 1, 1) == "/") then
            ok = false
        end
        if not ok then
            harness.problem = 'cwd is not an absolute path, "~" or a path that starts with "~/"'
            return
        end
        harness.cwd = cwd
    end
    if raw.check ~= nil then
        local check = extMod.argv(raw.check)
        if not check then
            harness.problem = "check is not a list of 1 to 64 strings"
            return
        end
        harness.check = check
    end
    if raw.open ~= nil then
        if type(raw.open) ~= "string" or not OPEN_PLACE[raw.open] then
            harness.problem = "open is not split, tab or detached"
            return
        end
        harness.open = OPEN_PLACE[raw.open]
    end
end

M.DEFAULT_HARNESSES = {
    { id = "agy", title = "Antigravity (agy)", argv = { "agy" }, bin = "agy", prompt_flag = "-i" },
    { id = "claude", title = "Claude Code (claude)", argv = { "claude" }, bin = "claude", prompt_flag = "" },
    { id = "codex", title = "Codex (codex)", argv = { "codex" }, bin = "codex", prompt_flag = "" },
    { id = "opencode", title = "OpenCode (opencode)", argv = { "opencode" }, bin = "opencode", prompt_flag = "--prompt" },
    { id = "aider", title = "Aider (aider)", argv = { "aider" }, bin = "aider", prompt_flag = "--message" },
    { id = "gemini", title = "Gemini CLI (gemini)", argv = { "gemini" }, bin = "gemini", prompt_flag = "-i" },
    { id = "shell", title = "Shell (default)", argv = {}, bin = nil, prompt_flag = nil },
}

-- Normalizes user-supplied custom presets from Scripts.config.agent-fleet.agents
-- and merges them with the built-in harnesses.
function M.resolveHarnesses(config: any?): { Harness }
    local list: { Harness } = {}
    local byId: { [string]: number } = {}

    -- User presets come first so custom profiles show at the top.
    local custom = type(config) == "table" and config.agents
    if type(custom) == "table" then
        for _, raw in ipairs(custom) do
            if #list >= 32 then
                break
            end
            if type(raw) == "table" and type(raw.id) == "string" and raw.id ~= "" then
                local id = st.cleanText(raw.id, 48)
                local argv: { string } = {}
                local validArgv = true
                local rawCmd = if raw.argv ~= nil then raw.argv else raw.command
                if type(rawCmd) == "table" then
                    for _, a in ipairs(rawCmd) do
                        if type(a) == "string" and a ~= "" then
                            table.insert(argv, a)
                        else
                            validArgv = false
                            break
                        end
                    end
                    -- A map, or a list with a hole, has keys that the loop did not read.
                    local keys = 0
                    for _ in pairs(rawCmd) do
                        keys += 1
                    end
                    if keys ~= #argv then
                        validArgv = false
                    end
                elseif type(rawCmd) == "string" and rawCmd ~= "" then
                    argv = { rawCmd }
                elseif rawCmd ~= nil then
                    -- A value of another type is no command: only no argv and an empty list start the shell.
                    validArgv = false
                end
                if not byId[id] then
                    local title = type(raw.title) == "string" and raw.title ~= "" and st.cleanText(raw.title, 80) or id
                    local pf = type(raw.prompt_flag) == "string" and raw.prompt_flag or nil
                    local harness: Harness = {
                        id = id,
                        title = title,
                        argv = argv,
                        bin = argv[1],
                        prompt_flag = pf,
                    }
                    if validArgv then
                        readLaunchFields(harness, raw)
                    else
                        -- The preset keeps its ID, so that no built-in preset starts in its place.
                        harness.argv = {}
                        harness.bin = nil
                        harness.problem = "argv is not a text or a list of texts that are not empty"
                    end
                    table.insert(list, harness)
                    byId[id] = #list
                end
            end
        end
    end

    for _, def in ipairs(M.DEFAULT_HARNESSES) do
        if not byId[def.id] then
            table.insert(list, {
                id = def.id,
                title = def.title,
                argv = table.clone(def.argv),
                bin = def.bin,
                prompt_flag = def.prompt_flag,
            })
            byId[def.id] = #list
        end
    end

    -- Pin default_agent to the top when configured.
    local defaultId = type(config) == "table" and type(config.default_agent) == "string" and config.default_agent or ""
    if defaultId ~= "" and byId[defaultId] and byId[defaultId] > 1 then
        local idx = byId[defaultId]
        local entry = table.remove(list, idx)
        table.insert(list, 1, entry)
    end
    return list
end

-- Detects which harness binaries are installed on PATH in one fast exec call.
function M.detectInstalled(harnesses: { Harness }): { [string]: boolean }
    local bins: { string } = {}
    local seen: { [string]: boolean } = {}
    for _, h in ipairs(harnesses) do
        if h.bin and h.bin ~= "" and not seen[h.bin] then
            seen[h.bin] = true
            table.insert(bins, h.bin)
        end
    end
    local found: { [string]: boolean } = {}
    if #bins == 0 then
        return found
    end
    local argv = {
        "sh",
        "-c",
        'for b in "$@"; do command -v "$b" >/dev/null 2>&1 && printf "%s\\n" "$b"; done; true',
        "_",
    }
    for _, b in ipairs(bins) do
        table.insert(argv, b)
    end
    local data = afterglow.await(afterglow.exec("detect-agents", argv, { timeout_ms = 2000, max_bytes = 4096 }))
    if data and type(data.stdout) == "string" then
        for ln in string.gmatch(data.stdout, "[^\r\n]+") do
            local clean = string.match(ln, "^%s*(.-)%s*$") or ""
            if clean ~= "" then
                found[clean] = true
            end
        end
    end
    return found
end

function M.sanitizeName(raw: string): string
    local clean = string.gsub(raw, "[^A-Za-z0-9_%-]+", "-")
    clean = string.gsub(clean, "^%-+", "")
    clean = string.gsub(clean, "%-+$", "")
    if clean == "" then
        return "agent"
    end
    return string.sub(clean, 1, 48)
end

-- A session name from @p base that no session in @p sessions has.
function M.freeSessionName(base: string, sessions: { st.MuxSession }): string
    local taken: { [string]: boolean } = {}
    for _, sess in ipairs(sessions) do
        taken[sess.name] = true
    end
    local stem = M.sanitizeName(base)
    for n = 1, 999 do
        local name = stem .. "-" .. tostring(n)
        if not taken[name] then
            return name
        end
    end
    return stem
end

local function buildArgv(harness: Harness, promptText: string?): { string }
    local argv = table.clone(harness.argv)
    local p = promptText and (string.match(promptText, "^%s*(.-)%s*$") or "") or ""
    if p ~= "" and #argv > 0 and harness.prompt_flag ~= nil then
        if harness.prompt_flag ~= "" then
            table.insert(argv, harness.prompt_flag)
        end
        table.insert(argv, p)
    end
    return argv
end

-- Formats harness choices, showing only binaries detected on PATH (plus shell).
local function harnessSelectItems(harnesses: { Harness }, installed: { [string]: boolean }, includeFanout: boolean): { { id: string, title: string } }
    local items = {}
    for _, h in ipairs(harnesses) do
        if not h.bin or installed[h.bin] then
            table.insert(items, { id = h.id, title = h.title })
        end
    end
    if includeFanout then
        table.insert(items, { id = "__fanout__", title = "⚡ Parallel fan-out across worktrees…" })
    end
    return items
end

local function findHarness(harnesses: { Harness }, id: string): Harness?
    for _, h in ipairs(harnesses) do
        if h.id == id then
            return h
        end
    end
    return nil
end

-- The directory of a preset with "~" as the home directory, or nil for a
-- preset with none.
local function presetDir(harness: Harness, homeDir: string?): string?
    local cwd = harness.cwd
    if not cwd then
        return nil
    end
    if homeDir and homeDir ~= "" then
        if cwd == "~" then
            return homeDir
        elseif string.sub(cwd, 1, 2) == "~/" then
            return homeDir .. string.sub(cwd, 2)
        end
    end
    return cwd
end

-- Why @p harness cannot start from @p pane, or nil. A preset with a field
-- that breaks a rule starts nothing. The environment, the directory and
-- the check of a preset are for this computer only.
local function presetProblem(harness: Harness, pane: any): string?
    if harness.problem then
        return string.format('The preset "%s" starts nothing: %s', harness.id, harness.problem)
    end
    if (harness.env or harness.cwd or harness.check) and ((pane.context or "") ~= "" or (pane.session_host or "") ~= "") then
        return string.format('The preset "%s" has env, cwd or check, which work only in a pane of this computer', harness.id)
    end
    return nil
end

-- Runs the check of a preset in @p dir, with the environment of the preset
-- and no shell. Returns true and what the check printed, or false and why
-- the agent does not start. A preset with no check passes with no text.
local function runCheck(harness: Harness, dir: string?): (boolean, string?)
    if not harness.check then
        return true, nil
    end
    local options = {
        cwd = (dir and string.sub(dir, 1, 1) == "/") and dir or nil,
        env = harness.env,
        timeout_ms = M.CheckTimeoutMs,
        max_bytes = M.CheckMaxBytes,
    }
    -- A name of its own, so that the checks of two spawn dialogs run side by side.
    checks += 1
    local data, err, res = afterglow.await(afterglow.exec("spawn-check:" .. tostring(checks), harness.check, options))
    local printed = data or (res and res.data) or {}
    local text = (type(printed.stdout) == "string" and printed.stdout or "") .. "\n" .. (type(printed.stderr) == "string" and printed.stderr or "")
    text = st.cleanText(string.match(text, "^%s*(.-)%s*$") or "", st.MaxText)
    if data then
        return true, if text ~= "" then text else nil
    end
    local why = "it gave no result"
    local code = err and err.code or ""
    if code == "process_failed" then
        why = "status " .. tostring(printed.exit_code or "?")
    elseif code == "timeout" then
        why = "it ran longer than 10 seconds"
    elseif code == "output_limit" then
        why = "it printed more than 64 KiB"
    elseif code == "spawn_failed" then
        why = "it could not start"
    elseif err and type(err.message) == "string" then
        why = st.cleanText(err.message, 128)
    end
    return false, string.format('The check of the preset "%s" failed (%s)%s', harness.id, why, text ~= "" and (": " .. text) or "")
end

-- Why @p harness cannot start in a detached session, or nil. A session
-- takes no environment: the env program sets it, with no shell. That
-- program cannot start the shell, and it reads a first argument with "="
-- as one more variable.
local function detachProblem(harness: Harness): string?
    if not harness.env or next(harness.env) == nil then
        return nil
    end
    if #harness.argv == 0 then
        return string.format('The preset "%s" has env and no argv, so it cannot start in a detached session', harness.id)
    end
    if string.find(harness.argv[1], "=", 1, true) then
        return string.format('The preset "%s" has env and "=" in the first argument of its argv, so it cannot start in a detached session', harness.id)
    end
    -- The env program, the variables and the command are one argument list, with room for a prompt and its option.
    local count = 0
    for _ in pairs(harness.env) do
        count += 1
    end
    if 1 + count + #harness.argv + 2 > extMod.MaxArgs then
        return string.format('The preset "%s" has too many env variables and arguments for a detached session', harness.id)
    end
    return nil
end

-- The places of a spawn, with the default place of the preset first.
local function placeItems(harness: Harness, items: { { id: string, title: string } }): { { id: string, title: string } }
    for i, item in ipairs(items) do
        if item.id == harness.open then
            table.remove(items, i)
            table.insert(items, 1, { id = item.id, title = item.title .. " (preset default)" })
            break
        end
    end
    return items
end

local function launchOne(
    pane: any,
    placeId: string,
    argv: { string },
    targetCwd: string?,
    label: string,
    muxSessions: { st.MuxSession },
    agentSessions: boolean,
    presetEnv: { [string]: string }?
): (Spawned?, string?)
    if placeId == "mux-detach" then
        local command = argv
        if presetEnv and next(presetEnv) ~= nil then
            -- The callers refuse a preset with a detachProblem before they make a worktree. This is the last guard.
            if #argv == 0 or string.find(argv[1], "=", 1, true) then
                return nil, "The preset cannot start in a detached session"
            end
            local names: { string } = {}
            for name in pairs(presetEnv) do
                table.insert(names, name)
            end
            table.sort(names)
            command = { "env" }
            for _, name in ipairs(names) do
                table.insert(command, name .. "=" .. presetEnv[name])
            end
            for _, arg in ipairs(argv) do
                table.insert(command, arg)
            end
            if #command > extMod.MaxArgs then
                return nil, "The command of the preset with its env has more than 64 arguments"
            end
        end
        local sessName = M.freeSessionName(label, muxSessions)
        local created, err = afterglow.await(afterglow.mux_new({
            name = sessName,
            cwd = targetCwd,
            command = command,
            agent = agentSessions,
            detach = true,
        }))
        if not created then
            return nil, (err and err.message) or "Could not start the session"
        end
        return { session = created.name or sessName, label = label, working = #argv > 0 }, nil
    end

    local env: { [string]: string } = table.clone(presetEnv or {})
    env.AFTERGLOW_AGENT_NAME = label
    local options = { cwd = targetCwd, env = env }
    local launchEffect
    if placeId == "split-right" then
        launchEffect = afterglow.split(pane, "right", argv, options)
    elseif placeId == "split-down" then
        launchEffect = afterglow.split(pane, "down", argv, options)
    else
        launchEffect = afterglow.new_tab(pane, targetCwd, argv, options)
    end

    local created, err = afterglow.await(launchEffect)
    if not created or not created.pane_id then
        return nil, (err and err.message) or "Could not open the pane"
    end
    return { pane_id = created.pane_id, label = label, working = #argv > 0 }, nil
end

-- Spawns an agent into an explicit directory (e.g. from the Worktrees inspector).
function M.runInDirectory(
    pane: any,
    targetDir: string,
    branchLabel: string?,
    muxSessions: { st.MuxSession },
    config: any,
    installedCache: { [string]: boolean }?
): (Spawned?, string?)
    if not pane then
        return nil, "No pane"
    end
    local harnesses = M.resolveHarnesses(config)
    local installed = installedCache or M.detectInstalled(harnesses)
    local chosen = afterglow.await(afterglow.select(pane, "Spawn agent in " .. st.truncate(branchLabel or st.basename(targetDir), 36), harnessSelectItems(harnesses, installed, false)))
    if not chosen then
        return nil, nil
    end
    local h = findHarness(harnesses, chosen.id)
    if not h then
        return nil, "Unknown agent preset"
    end
    local problem = presetProblem(h, pane)
    if problem then
        return nil, problem
    end
    local place = afterglow.await(afterglow.select(pane, "Spawn agent · Place", placeItems(h, {
        { id = "new-tab", title = "New tab" },
        { id = "split-right", title = "Split right" },
        { id = "split-down", title = "Split down" },
        { id = "mux-detach", title = "Detached mux session" },
    })))
    if not place then
        return nil, nil
    end
    if place.id == "mux-detach" and detachProblem(h) then
        return nil, detachProblem(h)
    end
    local passed, printed = runCheck(h, targetDir)
    if not passed then
        return nil, printed
    end
    local label = branchLabel and branchLabel ~= "" and (h.id .. ":" .. M.sanitizeName(branchLabel)) or h.id
    local made, err = launchOne(pane, place.id, h.argv, targetDir, label, muxSessions, config and config.agent_sessions == true, h.env)
    if made then
        made.notice = printed
    end
    return made, err
end

-- Parallel fan-out across 2 or 3 isolated Git worktrees (capped at 3 to stay
-- within Afterglow's structural rate limit of 3 per 10 seconds).
function M.runFanout(
    pane: any,
    muxSessions: { st.MuxSession },
    config: any,
    homeDir: string?,
    installedCache: { [string]: boolean }?
): ({ Spawned }, string?)
    if not pane then
        return {}, "No pane"
    end
    local localProblem = triageMod.localDirectoryProblem(pane)
    if localProblem then
        return {}, localProblem
    end
    local harnesses = M.resolveHarnesses(config)
    local installed = installedCache or M.detectInstalled(harnesses)

    local pattern = afterglow.await(afterglow.select(pane, "Parallel fan-out · Mode", {
        { id = "same-2", title = "2× same agent in parallel worktrees" },
        { id = "same-3", title = "3× same agent in parallel worktrees" },
        { id = "compare-2", title = "Compare 2 different agents side-by-side" },
        { id = "compare-3", title = "Compare 3 different agents side-by-side" },
    }))
    if not pattern then
        return {}, nil
    end

    local picks: { Harness } = {}
    local agentItems = harnessSelectItems(harnesses, installed, false)
    if pattern.id == "same-2" or pattern.id == "same-3" then
        local count = pattern.id == "same-3" and 3 or 2
        local ch = afterglow.await(afterglow.select(pane, "Fan-out · Agent (" .. tostring(count) .. "×)", agentItems))
        if not ch then
            return {}, nil
        end
        local h = findHarness(harnesses, ch.id)
        if not h then
            return {}, "Unknown agent preset"
        end
        for _ = 1, count do
            table.insert(picks, h)
        end
    else
        local count = pattern.id == "compare-3" and 3 or 2
        for idx = 1, count do
            local ch = afterglow.await(afterglow.select(pane, "Fan-out · Agent " .. tostring(idx) .. " of " .. tostring(count), agentItems))
            if not ch then
                return {}, nil
            end
            local h = findHarness(harnesses, ch.id)
            if not h then
                return {}, "Unknown agent preset"
            end
            table.insert(picks, h)
        end
    end

    for _, h in ipairs(picks) do
        local problem = presetProblem(h, pane)
        if problem then
            return {}, problem
        end
    end

    local stemRes = afterglow.await(afterglow.prompt(pane, "Branch prefix for fan-out worktrees", "feat/"))
    local stem = stemRes and type(stemRes.text) == "string" and (string.match(stemRes.text, "^%s*(.-)%s*$") or "") or ""
    if stem == "" then
        return {}, nil
    end
    stem = string.gsub(stem, "/+$", "")

    local branches = wtMod.listBaseBranches(pane.cwd)
    local baseItems = {}
    for _, b in ipairs(branches) do
        table.insert(baseItems, { id = b, title = b == "HEAD" and "HEAD (current commit)" or b })
    end
    local baseChoice = afterglow.await(afterglow.select(pane, "Fan-out · Base branch", baseItems))
    if not baseChoice then
        return {}, nil
    end

    local placeChoice = afterglow.await(afterglow.select(pane, "Fan-out · Place", placeItems(picks[1], {
        { id = "new-tab", title = "New tabs (one per worktree)" },
        { id = "split-right", title = "Splits in current tab" },
        { id = "mux-detach", title = "Detached mux sessions" },
    })))
    if not placeChoice then
        return {}, nil
    end
    if placeChoice.id == "mux-detach" then
        for _, h in ipairs(picks) do
            local problem = detachProblem(h)
            if problem then
                return {}, problem
            end
        end
    end

    local promptRes = afterglow.await(afterglow.prompt(pane, "Initial prompt for all workers (optional)", ""))
    local initPrompt = promptRes and type(promptRes.text) == "string" and (string.match(promptRes.text, "^%s*(.-)%s*$") or "") or ""

    local root, rootErr = wtMod.repoRoot(pane.cwd)
    if not root then
        return {}, rootErr or "Could not find the root of the Git repository"
    end

    -- The check of each preset runs once, in the directory of the pane, before any worktree is made.
    local checked: { [string]: boolean } = {}
    local notices: { string } = {}
    for _, h in ipairs(picks) do
        if not checked[h.id] then
            checked[h.id] = true
            local passed, printed = runCheck(h, pane.cwd)
            if not passed then
                return {}, printed
            end
            if printed then
                table.insert(notices, printed)
            end
        end
    end

    local sameMode = pattern.id == "same-2" or pattern.id == "same-3"
    local spawned: { Spawned } = {}
    local errors: { string } = {}
    local usedNames: { [string]: number } = {}

    for idx, h in ipairs(picks) do
        local suffix
        if sameMode then
            suffix = tostring(idx)
        else
            usedNames[h.id] = (usedNames[h.id] or 0) + 1
            suffix = usedNames[h.id] == 1 and h.id or (h.id .. "-" .. tostring(usedNames[h.id]))
        end
        local branch = stem .. "-" .. suffix
        local wtPath, wtErr = wtMod.create(
            pane.cwd,
            branch,
            baseChoice.id,
            config and config.worktree_dir,
            config and config.worktree_setup_cmd,
            homeDir,
            root
        )
        if not wtPath then
            table.insert(errors, branch .. ": " .. (wtErr or "worktree failed"))
        else
            local argv = buildArgv(h, initPrompt)
            local label = h.id .. ":" .. M.sanitizeName(branch)
            local made, lErr = launchOne(
                pane,
                placeChoice.id,
                argv,
                wtPath,
                label,
                muxSessions,
                config and config.agent_sessions == true,
                h.env
            )
            if made then
                if #spawned == 0 and #notices > 0 then
                    made.notice = table.concat(notices, " · ")
                end
                table.insert(spawned, made)
            else
                table.insert(errors, branch .. ": " .. (lErr or "launch failed"))
            end
        end
    end

    local errSummary = #errors > 0 and table.concat(errors, ", ") or nil
    return spawned, errSummary
end

-- Runs the single-agent spawn dialogs (with shortcut to parallel fan-out and
-- reuse of existing worktrees). Returns a list of spawned entries (1 for normal,
-- up to 3 for fan-out), or empty + optional error.
function M.run(
    pane: any,
    muxSessions: { st.MuxSession },
    config: any,
    homeDir: string?,
    installedCache: { [string]: boolean }?
): ({ Spawned }, string?)
    if not pane then
        return {}, "No pane"
    end

    local harnesses = M.resolveHarnesses(config)
    local installed = installedCache or M.detectInstalled(harnesses)
    local localProblem = triageMod.localDirectoryProblem(pane)

    -- 1. The program (or parallel fan-out)
    local chosenHarness = afterglow.await(
        afterglow.select(pane, "Spawn agent · Program", harnessSelectItems(harnesses, installed, not localProblem))
    )
    if not chosenHarness then
        return {}, nil
    end

    if chosenHarness.id == "__fanout__" then
        return M.runFanout(pane, muxSessions, config, homeDir, installed)
    end

    local harness = findHarness(harnesses, chosenHarness.id)
    if not harness then
        return {}, "Unknown agent preset"
    end
    local problem = presetProblem(harness, pane)
    if problem then
        return {}, problem
    end

    -- 2. The directory: of the preset, current, new worktree, or existing worktree
    local isoItems = {
        { id = "current", title = "Current directory (" .. st.truncate(st.basename(pane.cwd), 40) .. ")" },
    }
    local presetCwd = presetDir(harness, homeDir)
    if presetCwd then
        table.insert(isoItems, 1, { id = "preset", title = "Directory of the preset (" .. st.truncate(presetCwd, 40) .. ")" })
    end
    local existingWorktrees = {}
    if not localProblem then
        local wtDirLabel = (type(config) == "table" and type(config.worktree_dir) == "string" and config.worktree_dir ~= "")
                and config.worktree_dir
            or ".worktrees"
        table.insert(isoItems, { id = "worktree", title = "New Git worktree (" .. st.truncate(wtDirLabel, 24) .. "/<branch>)" })
        existingWorktrees = wtMod.listWorktrees(pane.cwd)
        if #existingWorktrees > 1 then
            table.insert(isoItems, {
                id = "existing",
                title = string.format("Existing Git worktree (%d available)…", #existingWorktrees),
            })
        end
    end
    local iso = afterglow.await(afterglow.select(pane, "Spawn agent · Directory", isoItems))
    if not iso then
        return {}, nil
    end

    local targetCwd = (not localProblem) and pane.cwd or nil
    local label = harness.id
    local checked = false
    local passed: boolean, printed: string? = true, nil

    if iso.id == "preset" then
        targetCwd = presetCwd
    elseif iso.id == "worktree" then
        local branchRes = afterglow.await(afterglow.prompt(pane, "Branch of the worktree", "feat/"))
        local branch = branchRes and type(branchRes.text) == "string" and (string.match(branchRes.text, "^%s*(.-)%s*$") or "") or ""
        if branch == "" then
            return {}, nil
        end
        local baseBranches = wtMod.listBaseBranches(pane.cwd)
        local baseChoice = nil
        if #baseBranches > 1 then
            local baseItems = {}
            for _, b in ipairs(baseBranches) do
                table.insert(baseItems, { id = b, title = b == "HEAD" and "HEAD (current commit)" or b })
            end
            baseChoice = afterglow.await(afterglow.select(pane, "Base branch for " .. st.truncate(branch, 32), baseItems))
            if not baseChoice then
                return {}, nil
            end
        end
        -- The check runs before the worktree exists, in the directory of the pane: a check that fails makes nothing.
        passed, printed = runCheck(harness, pane.cwd)
        if not passed then
            return {}, printed
        end
        checked = true
        local wtPath, wtErr = wtMod.create(
            pane.cwd,
            branch,
            baseChoice and baseChoice.id or nil,
            config and config.worktree_dir,
            config and config.worktree_setup_cmd,
            homeDir
        )
        if not wtPath then
            return {}, wtErr or "Could not make the worktree"
        end
        targetCwd = wtPath
        label = harness.id .. ":" .. M.sanitizeName(branch)
    elseif iso.id == "existing" then
        local wtItems = {}
        for idx, wt in ipairs(existingWorktrees) do
            if not wt.bare then
                local tag = wt.is_main and " [main]" or ""
                table.insert(wtItems, {
                    id = tostring(idx),
                    title = wt.branch .. tag .. " · " .. st.truncate(wt.path, 48),
                })
            end
        end
        if #wtItems == 0 then
            return {}, "No selectable worktrees found"
        end
        local picked = afterglow.await(afterglow.select(pane, "Spawn agent · Existing worktree", wtItems))
        if not picked then
            return {}, nil
        end
        local wt = existingWorktrees[tonumber(picked.id) or 0]
        if not wt then
            return {}, nil
        end
        targetCwd = wt.path
        label = harness.id .. ":" .. M.sanitizeName(wt.branch)
    end

    -- 3. The place
    local places = {
        { id = "split-right", title = "Split right" },
        { id = "split-down", title = "Split down" },
        { id = "new-tab", title = "New tab" },
    }
    -- A preset that cannot start detached does not offer that place.
    if targetCwd and not detachProblem(harness) then
        table.insert(places, { id = "mux-detach", title = "Detached mux session" })
    end
    local place = afterglow.await(afterglow.select(pane, "Spawn agent · Place", placeItems(harness, places)))
    if not place then
        return {}, nil
    end

    -- 4. The check of the preset, in the directory of the agent. A check that fails starts nothing.
    if not checked then
        passed, printed = runCheck(harness, targetCwd)
        if not passed then
            return {}, printed
        end
    end

    local made, err = launchOne(
        pane,
        place.id,
        harness.argv,
        targetCwd,
        label,
        muxSessions,
        config and config.agent_sessions == true,
        harness.env
    )
    if not made then
        return {}, err
    end
    made.notice = printed
    return { made }, nil
end

return M
