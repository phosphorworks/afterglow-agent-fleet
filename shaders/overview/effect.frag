// SPDX-FileCopyrightText: 2026 Phosphor Works Team
// SPDX-License-Identifier: LGPL-2.1-or-later
//
// Agent Fleet Overview: the pane overview of flat_overview.glsl, for the
// fleet. Each tab is a small picture of its panes, each pane in its real
// place, so the status header of each agent pane shows on its card. The
// number chip goes in the bottom corner, off that header. The chip of the
// highlighted card takes a tint of the blue of the theme and its number the
// first color of the gradient, which also colors the rim and the halo. Every
// color comes from the terminal colors of the pane, which are the theme of
// the window unless a program changes them (OSC 4, 10 and 11). The gradient
// goes from blue through magenta to cyan: the bright colors (8-15) for a
// dark theme and the normal ones (0-7) for a light one, as the docks of the
// package take them.

int fleetTone(int normal) {
    const vec3 luma = vec3(0.2126, 0.7152, 0.0722);
    bool dark = dot(srgbToLinear(uBackgroundColor.rgb), luma) < dot(srgbToLinear(uForegroundColor.rgb), luma);
    return normal + (dark ? 8 : 0);
}

// The gradient at t, 0 to 1, sRGB: blue, magenta, cyan.
vec3 fleetGradient(float t) {
    t = clamp(t, 0.0, 1.0);
    vec3 blue = paletteColor(fleetTone(4));
    vec3 magenta = paletteColor(fleetTone(5));
    vec3 cyan = paletteColor(fleetTone(6));
    return t < 0.5 ? mix(blue, magenta, t * 2.0) : mix(magenta, cyan, t * 2.0 - 1.0);
}

#define OVERVIEW_TINT(t) fleetGradient(t)
#define OVERVIEW_GLOW p_glow
#define OVERVIEW_REACH p_reach
#define OVERVIEW_NUMBER_BOTTOM
#define OVERVIEW_CHIP(focus) vec4(mix(uBackgroundColor.rgb, paletteColor(fleetTone(4)), 0.25 * focus), 0.85)
#define OVERVIEW_DIGIT(focus) mix(uForegroundColor.rgb, fleetGradient(0.0), focus)

#include <flat_overview.glsl>

vec4 pTerminal(vec2 uv) {
    return flatOverview(uv);
}
