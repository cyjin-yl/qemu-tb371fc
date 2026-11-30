#version 300 es
precision highp float;
layout(location=0) in highp vec2 a_position;
layout(location=1) in highp vec3 a_color;
layout(location=2) in highp float a_gate;
layout(location=3) in highp float a_w;
uniform highp vec2 u_scale;
uniform highp vec2 u_offset;
uniform highp vec3 u_vertex_gain;
uniform highp vec3 u_vertex_bias;
out highp vec4 capture_position;
out highp vec3 v_color;
out highp float v_gate;
void main() {
    highp vec2 p = a_position * u_scale + u_offset;
    capture_position = vec4(p * a_w, 0.0, a_w);
    gl_Position = capture_position;
    v_color = a_color * u_vertex_gain + u_vertex_bias;
    v_gate = a_gate;
}
