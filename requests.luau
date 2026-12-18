-- SPDX-FileCopyrightText: 2026 Phosphor Works Team
-- SPDX-License-Identifier: GPL-3.0-or-later

-- The requests that wait for the user: a permission for one tool call, or a
-- question with options. A request comes in through the `request` command,
-- whose run stays open until the answer. The requests are in this table only:
-- they never go to a user variable, to the saved state or to a log.
local st = require("state")
local json = require("json")

local M = {}

export type Option = { label: string, description: string }

export type Question = {
    question: string,
    header: string,
    multi: boolean,
    options: { Option },
    chosen: { [number]: boolean },
    other: string,
}

export type Request = {
    handle: number, -- short and stable: dock items name a request by it
    pane_id: number,
    kind: string, -- "permission" or "question"
    tool: string,
    text: string,
    sub_id: string?,
    sub_name: string,
    host: string,
    -- The request holds the dialog of its agent back: the agent asks in its terminal only
    -- after the run ends. The tab then has a button that ends the run at once.
    holds: boolean,
    questions: { Question },
    since: number,
    deadline: number,
    -- A request takes a report of its pane only after the pane reported
    -- blocked for it: the reports from before the request do not end it.
    armed: boolean,
    decision: string?, -- "allow", "deny" or "none", once the request has its answer
    reason: string,
}

export type Store = {
    list: { Request },
    next_handle: number,
    -- When a request ended last with no answer of the user, or the buttons of a
    -- request moved on the screen with no action of the user in the tab.
    moved_tick: number,
    -- The row of the buttons of each request in the tab of each window, at its last draw.
    layout: { [number]: { [any]: number } },
    -- The windows that did not show the tab at their last draw.
    hidden: { [number]: boolean },
    -- When a request of each pane ended last with no answer of the user.
    ended: { [number]: number },
    -- When the user last acted: a press or a scroll in a dock, a command, an answer of a key.
    touched_tick: number,
}

-- The requests that wait at once. Each one keeps a handler of the script
-- waiting, and a script has 16 of them for all its work.
M.MaxOpen = 8
-- The requests of one pane that wait at once: one pane cannot take every place.
M.MaxOpenPerPane = 4
-- The ticks that the tab refuses an answer after its rows moved. The user
-- answers what is on the screen, not what came there in the moment of the press.
M.SettleTicks = 2
-- The longest call, in bytes. The tab shows a call whole, on as many lines as it needs.
M.MaxText = 1024
M.MaxQuestions = 4
M.MaxOptions = 8
M.MaxLabel = 128
M.MaxQuestionText = 512
M.MaxAnswer = 1024

function M.new(): Store
    return { list = {}, next_handle = 1, moved_tick = -999, layout = {}, hidden = {}, ended = {}, touched_tick = -999 }
end

-- The code points that do not show: the controls, the bidirectional
-- controls, the characters with no width and the blank characters past the
-- space. A text with one of them can show another call than the one that
-- runs, or move a part of it out of sight. The hook of the package sends a
-- space in their place.
local Hidden: { { number } } = {
    { 0x00, 0x1F }, { 0x7F, 0xA0 }, { 0xAD, 0xAD }, { 0x034F, 0x034F }, { 0x0600, 0x0605 }, { 0x061C, 0x061C },
    { 0x06DD, 0x06DD }, { 0x070F, 0x070F }, { 0x0890, 0x0891 }, { 0x08E2, 0x08E2 }, { 0x115F, 0x1160 },
    { 0x1680, 0x1680 }, { 0x17B4, 0x17B5 }, { 0x180B, 0x180F }, { 0x2000, 0x200F }, { 0x2028, 0x202F }, { 0x205F, 0x206F },
    { 0x2800, 0x2800 }, { 0x3000, 0x3000 }, { 0x3164, 0x3164 }, { 0xD800, 0xDFFF }, { 0xFE00, 0xFE0F },
    { 0xFEFF, 0xFEFF }, { 0xFFA0, 0xFFA0 }, { 0xFFF0, 0xFFFB }, { 0x110BD, 0x110BD }, { 0x110CD, 0x110CD },
    { 0x13430, 0x1343F }, { 0x1BCA0, 0x1BCA3 }, { 0x1D173, 0x1D17A }, { 0xE0000, 0xE0FFF },
}

-- What a question and its options must not have: the controls, the
-- bidirectional controls and the surrogates. A question is not a call, so its
-- other characters stay, as the no-break space of French and the joiners of
-- Persian. The answer names its question by the exact text.
local Reordering: { { number } } = {
    { 0x00, 0x1F }, { 0x7F, 0x9F }, { 0x061C, 0x061C }, { 0x200E, 0x200F }, { 0x2028, 0x202E }, { 0x2066, 0x2069 },
    { 0xD800, 0xDFFF },
}

local function scanRanges(value: string, ranges: { { number } }): boolean
    for _, cp in utf8.codes(value) do
        if cp > 0x7E or cp < 0x20 then
            for _, range in ipairs(ranges) do
                if cp >= range[1] and cp <= range[2] then
                    return true
                end
            end
        end
    end
    return false
end

-- Whether a text of a call has a code point that does not show, or is not UTF-8.
local function hasHidden(value: string): boolean
    local ok, found = pcall(scanRanges, value, Hidden)
    return not ok or found
end

-- Whether a text of a question has a control or a bidirectional control, or is not UTF-8.
local function hasReordering(value: string): boolean
    local ok, found = pcall(scanRanges, value, Reordering)
    return not ok or found
end

local function text(value: any, limit: number): string?
    if type(value) ~= "string" then
        return nil
    end
    local clean = st.cleanText(value, limit)
    clean = string.match(clean, "^%s*(.-)%s*$") or ""
    return clean
end

-- Reads the JSON of a `request` run. Returns the fields of the request, or
-- nil and why the input is refused. The input can come from another host:
-- every field is checked, and a text over its limit is cut.
function M.parse(stdin: any): ({ [string]: any }?, string?)
    if type(stdin) ~= "string" or stdin == "" then
        return nil, "no request on standard input"
    end
    local data, err = json.decode(stdin)
    if type(data) ~= "table" then
        return nil, "the request is not a JSON object" .. (err and (": " .. err) or "")
    end
    local kind = data.kind
    if kind ~= "permission" and kind ~= "question" then
        return nil, 'the request needs "kind": "permission" or "question"'
    end
    -- A call is shown whole or not at all: the user never allows a part that the tab cut away
    -- or a character that the tab does not show.
    if data.text ~= nil and type(data.text) ~= "string" then
        return nil, "the text of a request is not a string"
    end
    if type(data.text) == "string" and #data.text > M.MaxText then
        return nil, "the text of a request has at most " .. tostring(M.MaxText) .. " bytes"
    end
    if data.tool ~= nil and (type(data.tool) ~= "string" or #data.tool > 64) then
        return nil, "the tool of a request is a string of at most 64 bytes"
    end
    for _, name in ipairs({ "text", "tool", "agent", "agent_name" }) do
        if type(data[name]) == "string" and hasHidden(data[name]) then
            return nil, "a text of a request has a character that does not show"
        end
    end
    local fields: { [string]: any } = {
        kind = kind,
        tool = text(data.tool, 64) or "",
        text = text(data.text, M.MaxText) or "",
        sub_id = st.cleanSubagentId(if type(data.agent) == "string" then data.agent else nil),
        sub_name = text(data.agent_name, 48) or "",
        -- The hook of the agent runs before the dialog of the agent, so the dialog comes only after this run.
        holds = kind == "permission" and data.holds_dialog == true,
        questions = {},
    }
    if kind == "permission" then
        if fields.tool == "" and fields.text == "" then
            return nil, "a permission request needs a tool or a text"
        end
        return fields, nil
    end
    if type(data.questions) ~= "table" or #data.questions < 1 or #data.questions > M.MaxQuestions then
        return nil, "a question request needs 1 to " .. tostring(M.MaxQuestions) .. " questions"
    end
    local seen: { [string]: boolean } = {}
    for _, raw in ipairs(data.questions) do
        if type(raw) ~= "table" then
            return nil, "a question is not an object"
        end
        -- The answer names its question by this text, so the text stays whole.
        local question = raw.question
        if type(question) ~= "string" or #question > M.MaxQuestionText or hasReordering(question) or not string.find(question, "%S") then
            return nil, "a question needs a text of 1 to " .. tostring(M.MaxQuestionText) .. " bytes on one line"
        end
        if seen[question] then
            return nil, "two questions have the same text"
        end
        seen[question] = true
        if type(raw.header) == "string" and hasReordering(raw.header) then
            return nil, "a text of a request has a character that does not show"
        end
        if type(raw.options) ~= "table" or #raw.options > M.MaxOptions then
            return nil, "a question needs at most " .. tostring(M.MaxOptions) .. " options"
        end
        local options: { Option } = {}
        for _, opt in ipairs(raw.options) do
            local label = type(opt) == "table" and opt.label
            -- A label of spaces alone would show no row to choose.
            if type(label) ~= "string" or #label > M.MaxLabel or hasReordering(label) or not string.find(label, "%S") then
                return nil, "an option needs a label of 1 to " .. tostring(M.MaxLabel) .. " bytes on one line"
            end
            if type(opt.description) == "string" and hasReordering(opt.description) then
                return nil, "a text of a request has a character that does not show"
            end
            table.insert(options, { label = label, description = text(opt.description, 256) or "" })
        end
        table.insert(fields.questions, {
            question = question,
            header = text(raw.header, 32) or "",
            multi = raw.multi == true or raw.multiSelect == true,
            options = options,
            chosen = {},
            other = "",
        })
    end
    return fields, nil
end

-- The requests that still wait, in the order of their arrival.
function M.open(store: Store): { Request }
    local out: { Request } = {}
    for _, req in ipairs(store.list) do
        if req.decision == nil then
            table.insert(out, req)
        end
    end
    return out
end

function M.openCount(store: Store): number
    return #M.open(store)
end

function M.forPane(store: Store, paneId: number): { Request }
    local out: { Request } = {}
    for _, req in ipairs(store.list) do
        if req.decision == nil and req.pane_id == paneId then
            table.insert(out, req)
        end
    end
    return out
end

function M.byHandle(store: Store, handle: number?): Request?
    for _, req in ipairs(store.list) do
        if req.handle == handle and req.decision == nil then
            return req
        end
    end
    return nil
end

-- Adds a request that waits. Returns nil when M.MaxOpen requests wait
-- already, or M.MaxOpenPerPane of this pane.
function M.add(store: Store, paneId: number, fields: { [string]: any }, host: string?, tick: number, waitSeconds: number): Request?
    if M.openCount(store) >= M.MaxOpen or #M.forPane(store, paneId) >= M.MaxOpenPerPane then
        return nil
    end
    local req: Request = {
        handle = store.next_handle,
        pane_id = paneId,
        kind = fields.kind,
        tool = fields.tool,
        text = fields.text,
        sub_id = fields.sub_id,
        sub_name = fields.sub_name,
        host = st.cleanText(host or "", 64),
        holds = fields.holds == true,
        questions = fields.questions,
        since = tick,
        deadline = tick + waitSeconds,
        armed = false,
        decision = nil,
        reason = "",
    }
    store.next_handle += 1
    table.insert(store.list, req)
    return req
end

-- Takes a request out of the store, when its run ends.
function M.remove(store: Store, req: Request)
    for i = #store.list, 1, -1 do
        if store.list[i] == req then
            table.remove(store.list, i)
        end
    end
end

-- Ends a request with no answer of the user. Its row leaves the tab at the
-- next draw, and the other rows move: the store keeps when.
function M.endUnanswered(store: Store, req: Request, reason: string, tick: number): boolean
    if not M.resolve(req, "none", reason) then
        return false
    end
    store.moved_tick = tick
    store.ended[req.pane_id] = tick
    return true
end

-- The user acted: a press or a scroll in a dock, a command from a key, an
-- answer. The next move of the rows of the tab is the user's own.
function M.touch(store: Store, tick: number)
    store.touched_tick = tick
end

-- A press that is not the user's: the rows that it moves are no move of the
-- user, also within a second of the last touch of the user.
function M.untouch(store: Store)
    store.touched_tick = -999
end

-- Records where the tab of a window shows the buttons of each request (by
-- its handle) and its other entries (by a name). With nil, the window does
-- not show the tab. The rows count as moved when the user did not act at
-- that time and one of these is true:
-- - The tab shows again with entries, or for the first time. Its buttons are
--   where other content was.
-- - The buttons of a request of both draws have another row: a scroll that a
--   focus change set back, a row that left, a window that changed its size.
-- - A request came in, and an entry below the requests has another row.
function M.drawn(store: Store, windowId: number, rows: { [any]: number }?, tick: number)
    if not rows then
        store.hidden[windowId] = true
        return
    end
    local was = store.layout[windowId]
    local shownAgain = store.hidden[windowId] == true or was == nil
    store.layout[windowId] = rows
    store.hidden[windowId] = nil
    if tick - store.touched_tick <= 1 then
        return
    end
    if shownAgain then
        if next(rows) ~= nil then
            store.moved_tick = tick
        end
        return
    end
    local before = was :: { [any]: number }
    local newRequest = false
    for key in pairs(rows) do
        if type(key) == "number" and before[key] == nil then
            newRequest = true
        end
    end
    for key, row in pairs(rows) do
        if before[key] and before[key] ~= row and (type(key) == "number" or newRequest) then
            store.moved_tick = tick
            return
        end
    end
end

-- Forgets the windows that closed.
function M.forgetWindows(store: Store, live: { [number]: boolean })
    for windowId in pairs(store.layout) do
        if not live[windowId] then
            store.layout[windowId] = nil
        end
    end
    for windowId in pairs(store.hidden) do
        if not live[windowId] then
            store.hidden[windowId] = nil
        end
    end
end

-- Whether a request of the pane ended a moment ago with no answer of the user. A key
-- of triage then was for that request, and not for the dialog of the pane.
function M.endedJustNow(store: Store, paneId: number, tick: number): boolean
    local ended = store.ended[paneId]
    return ended ~= nil and tick - ended < M.SettleTicks
end

-- Whether the buttons of the tab moved a moment ago with no action of the
-- user: a request ended with no answer, or a draw put them in another place.
-- A press then can land on a button that was not there when the user chose
-- to press.
function M.rowsMoved(store: Store, tick: number): boolean
    return tick - store.moved_tick < M.SettleTicks
end

-- Gives a request its answer. The run that waits for it prints the answer
-- and ends. Returns false for a request that has its answer already.
function M.resolve(req: Request, decision: string, reason: string?): boolean
    if req.decision ~= nil then
        return false
    end
    req.decision = decision
    req.reason = reason or ""
    return true
end

-- Whether the request belongs to the agent of the pane (subId nil) or to that subagent.
local function belongs(req: Request, paneId: number, subId: string?): boolean
    return req.pane_id == paneId and req.sub_id == subId
end

-- The pane, or its subagent subId, reported blocked: its requests now take
-- the next report as their end.
function M.arm(store: Store, paneId: number, subId: string?)
    for _, req in ipairs(store.list) do
        if req.decision == nil and belongs(req, paneId, subId) then
            req.armed = true
        end
    end
end

-- The pane, or its subagent subId, reported a state that is not blocked: the
-- agent goes on, so the requests that it armed have their answer elsewhere.
-- Returns how many requests ended.
function M.reported(store: Store, paneId: number, subId: string?, tick: number): number
    local n = 0
    for _, req in ipairs(store.list) do
        if req.decision == nil and req.armed and belongs(req, paneId, subId) then
            M.endUnanswered(store, req, "the agent went on", tick)
            n += 1
        end
    end
    return n
end

-- Ends every request of a pane with no answer: its program ended, or its
-- window no longer shows it. With subagentsOnly, only those of its subagents.
function M.dropPane(store: Store, paneId: number, reason: string, tick: number, subagentsOnly: boolean?): number
    local n = 0
    for _, req in ipairs(store.list) do
        if req.decision == nil and req.pane_id == paneId and (not subagentsOnly or req.sub_id ~= nil) then
            M.endUnanswered(store, req, reason, tick)
            n += 1
        end
    end
    return n
end

-- The answer of one question as the agent gets it: the chosen labels and the
-- other text, with ", " between them. Empty when nothing is chosen.
function M.answerOf(q: Question): string
    local parts: { string } = {}
    for i, opt in ipairs(q.options) do
        if q.chosen[i] then
            table.insert(parts, opt.label)
        end
    end
    if q.other ~= "" then
        table.insert(parts, q.other)
    end
    return table.concat(parts, ", ")
end

-- Whether each question of the request has an answer.
function M.complete(req: Request): boolean
    for _, q in ipairs(req.questions) do
        if M.answerOf(q) == "" then
            return false
        end
    end
    return #req.questions > 0
end

-- Chooses option index of question qIndex. A question with one answer keeps
-- only that option. A multi-select question switches the option.
function M.choose(req: Request, qIndex: number, index: number): boolean
    local q = req.questions[qIndex]
    if not q or not q.options[index] then
        return false
    end
    if q.multi then
        q.chosen[index] = if q.chosen[index] then nil else true
    else
        q.chosen = { [index] = true }
        q.other = ""
    end
    return true
end

-- Sets the text of the "Other" answer of question qIndex.
function M.setOther(req: Request, qIndex: number, value: string): boolean
    local q = req.questions[qIndex]
    if not q then
        return false
    end
    local clean = st.cleanText(value, M.MaxAnswer)
    q.other = string.match(clean, "^%s*(.-)%s*$") or ""
    if not q.multi and q.other ~= "" then
        q.chosen = {}
    end
    return true
end

-- The line that the run prints when it starts to wait.
function M.waitingLine(waitSeconds: number): string
    return json.encode({ waiting = true, wait_seconds = waitSeconds }) .. "\n"
end

-- The line that the run prints at its end.
function M.decisionLine(req: Request?, decision: string, reason: string?): string
    local out: { [string]: any } = { decision = decision }
    if reason and reason ~= "" then
        out.reason = reason
    end
    if req and decision == "allow" and req.kind == "question" then
        local answers: { [string]: string } = {}
        for _, q in ipairs(req.questions) do
            answers[q.question] = M.answerOf(q)
        end
        out.answers = answers
    end
    return json.encode(out) .. "\n"
end

-- What the docks show for a request: the tool and its call on one line.
function M.summary(req: Request): string
    if req.kind == "question" then
        local q = req.questions[1]
        return q and q.question or "A question"
    end
    if req.text ~= "" then
        return req.text
    end
    return req.tool
end

return M
