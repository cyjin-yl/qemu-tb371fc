#version 300 es
precision highp float;
precision highp int;
in highp vec3 v_color;
in highp float v_gate;
uniform highp vec3 u_fragment_gain;
uniform highp float u_fragment_bias;
uniform highp float u_threshold;
layout(location=0) out highp vec4 rgba8_color;
layout(location=1) out highp vec4 float_color;
layout(location=2) out highp uvec4 bit_color;
void main() {
    highp vec3 t = v_color * u_fragment_gain + vec3(u_fragment_bias);
    highp vec3 rgb;
    if (v_gate < u_threshold) {
        rgb = vec3(t.r * 0.5 + 0.125, t.g, 1.0 - t.b);
    } else {
        rgb = vec3(1.0 - t.r, t.g * 0.5 + 0.25, t.b);
    }
    highp vec4 value = vec4(rgb, 0.5 + 0.25 * v_gate);
    rgba8_color = value;
    float_color = value.wzyx;
    bit_color = floatBitsToUint(value.yxwz);
}
