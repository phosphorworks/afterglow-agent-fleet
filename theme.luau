-- SPDX-FileCopyrightText: 2026 Phosphor Works Team
-- SPDX-License-Identifier: GPL-3.0-or-later

-- The colors of the docks, from the theme of their window (Window.theme). No
-- color is the package's own. Afterglow derives the roles of each theme
-- (Window.theme.roles and .states). The window chrome starts from the same
-- roles, so the docks and the dialogs of a window look like one piece. The
-- surfaces and the muted texts are mixes of the theme's foreground and
-- background. The accent and the states are entries of its palette: a dark
-- theme gives its bright colors (8-15), a light one its normal colors (0-7),
-- as the rim and overview shaders take them. Each text keeps a contrast of
-- 4.5 to 1 on the surfaces it sits on, and a hint 3 to 1.
local M = {}

-- The roles of the docks: surfaces, texts and the accent.
export type Roles = {
    bar_bg: string,
    sidebar_bg: string,
    header_bg: string,
    surface: string,
    surface_hi: string,
    focused_bg: string,
    hover_bg: string,
    border: string,
    rule: string,
    text: string,
    text_strong: string,
    text_muted: string,
    text_subtle: string,
    accent: string,
    accent_ink: string,
    accent_dim: string,
    accent_bg: string,
    focus: string,
    mux_fg: string,
    violet: string,
    mux_bg: string,
    danger_bg: string,
    danger_fg: string,
}

-- The colors of a state: a tinted badge (fg on bg), a solid one (solid_fg on
-- solid_bg) for the states that need attention, and the color of its text.
export type StateColors = { fg: string, bg: string, solid_fg: string, solid_bg: string, text: string }

export type Colors = {
    key: string,
    roles: Roles,
    states: { [string]: StateColors },
}

-- The colors of the docks for @p theme, a Window.theme. key is the same for
-- the same colors.
function M.derive(theme: any): Colors
    local parts = { theme.foreground, theme.background }
    for _, color in ipairs(theme.palette) do
        table.insert(parts, color)
    end
    return { key = table.concat(parts, ","), roles = theme.roles :: any, states = theme.states :: any }
end

return M
