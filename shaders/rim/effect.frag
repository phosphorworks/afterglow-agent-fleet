// SPDX-FileCopyrightText: 2026 Phosphor Works Team
// SPDX-License-Identifier: LGPL-2.1-or-later
//
// Agent Fleet Rim: a pane shader that marks the state of the pane's agent
// with a line at the pane's edge and a halo inside it. The package sets the
// state on the signal channel that the channel parameter names:
//   0 idle (no line), 1 working, 2 blocked (needs input), 3 done, 4 error.
// Another value draws no line. The line is bright when the state changes and
// settles in settleSeconds. The pack reads only signalValue() and
// signalAge(), so Afterglow draws no frames for it after that.

#include <rim.glsl>

// The colors come from the pane's terminal colors, which are the theme of the
// window unless a program changes them (OSC 4, 10 and 11): blue for working,
// yellow for blocked, green for done and red for error. A dark theme gives
// its bright colors (8-15), a light one its normal colors (0-7), as the docks
// of the package take them. A line with less than 3:1 contrast on the
// background gets lighter on a dark theme and darker on a light one.
float luminance(vec3 c) {
    return dot(srgbToLinear(c), vec3(0.2126, 0.7152, 0.0722));
}

float contrast(float a, float b) {
    return (max(a, b) + 0.05) / (min(a, b) + 0.05);
}

vec3 stateColor(int state) {
    float ground = luminance(uBackgroundColor.rgb);
    bool dark = ground < luminance(uForegroundColor.rgb);
    int normal = state == 1 ? 4 : state == 2 ? 3 : state == 3 ? 2 : 1;
    vec3 color = paletteColor(normal + (dark ? 8 : 0));
    vec3 far = dark ? vec3(1.0) : vec3(0.0);
    for (int i = 0; i < 10 && contrast(luminance(color), ground) < 3.0; ++i)
        color = mix(color, far, 0.1 / (1.0 - 0.1 * float(i)));
    return color;
}

vec4 pTerminal(vec2 uv) {
    vec4 base = terminalTexel(uv);
    int channel = int(p_channel + 0.5);
    int state = int(floor(signalValue(channel) + 0.5));
    if (state < 1 || state > 4 || p_strength <= 0.001) return base;

    // A flash when the state changes, which settles to a level for the state:
    // the states that need the user stay brighter.
    float burst = exp(-max(signalAge(channel), 0.0) * 2.5);
    float settled = state == 4 ? 0.78 : state == 2 ? 0.72 : state == 3 ? 0.34 : 0.20;
    float intensity = (settled + burst * 0.65) * p_strength;
    float inside = rimDistance(terminalPixel(uv), vec4(vec2(0.0), iResolution));
    return drawRim(base, stateColor(state), inside, p_rimWidth, clamp(intensity, 0.0, 1.0), p_glowReach,
                   (0.20 + 0.32 * burst) * intensity * 0.42);
}
