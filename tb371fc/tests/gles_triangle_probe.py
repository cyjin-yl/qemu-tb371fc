#!/usr/bin/env python3
"""Bounded physical Adreno GLES baseline for QEMU's 8x8 triangle fixture.

Uses ordinary EGL/GLES APIs, an 8x8 RGBA8 color attachment, no MMIO,
no tracing changes, no surface visible to the user, and one draw call.
GLSL is semantically equivalent to the fixture; its compiled IR3 is not
claimed to be identical to the hand-authored QEMU IR3 test program.
"""
import argparse
import ctypes as C
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import struct
import time
import traceback

WIDTH = HEIGHT = 8
VERTICES = (-0.5, -0.5, 0.0, 1.0, 0.5, -0.5, 0.0, 1.0,
            -0.5, 0.0, 0.0, 1.0)
COLOR = (1.0, 0.25, 0.0, 1.0)
VS = b"attribute vec4 position; void main() { gl_Position = position; }"
FS = b"precision highp float; uniform vec4 color; void main() { gl_FragColor = color; }"


def default_case():
    expected = bytearray([0xa5] * (WIDTH * HEIGHT * 4))
    for x, y in [(2, 2), (3, 2), (4, 2), (2, 3)]:
        expected[(y * WIDTH + x) * 4:(y * WIDTH + x + 1) * 4] = bytes([255, 64, 0, 255])
    return {'id': 'baseline',
            'vertices': [list(VERTICES[i:i + 4]) for i in range(0, 12, 4)],
            'color': list(COLOR),
            'physical_reference': {'rgba8_hex': expected.hex(),
                                   'rgba8_sha256': hashlib.sha256(expected).hexdigest()}}


def validate_case(case):
    vertices, color = case['vertices'], case['color']
    if len(vertices) != 3 or any(len(v) != 4 for v in vertices) or len(color) != 4:
        raise ValueError('a case requires exactly three vec4 vertices and one vec4 color')
    values = [x for v in vertices for x in v] + color
    if not all(isinstance(x, (int, float)) and math.isfinite(x) for x in values):
        raise ValueError('all inputs must be finite numbers')
    if any(v[2:] != [0.0, 1.0] or any(abs(x) > 1.0 for x in v[:2]) for v in vertices):
        raise ValueError('this bounded probe requires clip-space x/y in [-1,1], z=0 and w=1')
    if any(x < 0.0 or x > 1.0 for x in color):
        raise ValueError('color components must be in [0,1]')
    a, b, c = vertices
    if (b[0] - a[0]) * (c[1] - a[1]) == (b[1] - a[1]) * (c[0] - a[0]):
        raise ValueError('a non-degenerate triangle is required')
    reference = case.get('physical_reference')
    if reference:
        raw = bytes.fromhex(reference['rgba8_hex'])
        if len(raw) != WIDTH * HEIGHT * 4 or hashlib.sha256(raw).hexdigest() != reference['rgba8_sha256']:
            raise ValueError('physical reference size/hash mismatch')


def run_case(case, out):
    validate_case(case)
    out.mkdir(parents=True, exist_ok=False)
    input_vertices = [x for vertex in case['vertices'] for x in vertex]
    input_color = case['color']
    started = time.monotonic()
    result = {'schema': 'tb371fc-physical-gles-triangle-v2',
              'passed': False,
              'case_id': case['id'],
              'scope': 'physical driver-compiled GLES rendering, equivalent geometry/color, not identical IR3',
              'width': WIDTH, 'height': HEIGHT, 'readback_origin': 'lower-left',
              'vertices': input_vertices, 'color': input_color,
              'vertices_f32le_hex': struct.pack('<12f', *input_vertices).hex(),
              'palette_f32le_hex': struct.pack('<4f', *input_color).hex(),
              'vertex_shader': VS.decode(), 'fragment_shader': FS.decode(),
              'source_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              'pid': os.getpid(), 'checks': []}
    display = surface = context = None
    egl = gl = None
    def check(name, ok, detail=None):
        result['checks'].append({'name': name, 'passed': bool(ok), 'detail': detail})
        if not ok:
            raise RuntimeError(f'{name}: {detail}')
    try:
        egl = C.CDLL('/system/lib64/libEGL.so')
        gl = C.CDLL('/system/lib64/libGLESv2.so')
        V, I, U, F = C.c_void_p, C.c_int, C.c_uint, C.c_float
        def api(lib, name, restype, *args):
            f = getattr(lib, name)
            f.restype, f.argtypes = restype, list(args)
            return f
        api(egl, 'eglGetDisplay', V, V)
        api(egl, 'eglInitialize', U, V, C.POINTER(I), C.POINTER(I))
        api(egl, 'eglBindAPI', U, U)
        api(egl, 'eglChooseConfig', U, V, C.POINTER(I), C.POINTER(V), I, C.POINTER(I))
        api(egl, 'eglCreatePbufferSurface', V, V, V, C.POINTER(I))
        api(egl, 'eglCreateContext', V, V, V, V, C.POINTER(I))
        api(egl, 'eglMakeCurrent', U, V, V, V, V)
        api(egl, 'eglGetError', I)
        api(egl, 'eglDestroyContext', U, V, V)
        api(egl, 'eglDestroySurface', U, V, V)
        api(egl, 'eglTerminate', U, V)
        api(egl, 'eglQueryString', C.c_char_p, V, I)
        api(gl, 'glGetString', C.c_char_p, U)
        api(gl, 'glGetError', U)
        api(gl, 'glDisable', None, U)
        api(gl, 'glCreateShader', U, U)
        api(gl, 'glShaderSource', None, U, I, C.POINTER(C.c_char_p), C.POINTER(I))
        api(gl, 'glCompileShader', None, U)
        api(gl, 'glGetShaderiv', None, U, U, C.POINTER(I))
        api(gl, 'glGetShaderInfoLog', None, U, I, C.POINTER(I), C.c_char_p)
        api(gl, 'glCreateProgram', U)
        api(gl, 'glAttachShader', None, U, U)
        api(gl, 'glBindAttribLocation', None, U, U, C.c_char_p)
        api(gl, 'glLinkProgram', None, U)
        api(gl, 'glGetProgramiv', None, U, U, C.POINTER(I))
        api(gl, 'glGetProgramInfoLog', None, U, I, C.POINTER(I), C.c_char_p)
        api(gl, 'glUseProgram', None, U)
        api(gl, 'glGetUniformLocation', I, U, C.c_char_p)
        api(gl, 'glUniform4f', None, I, F, F, F, F)
        api(gl, 'glGenTextures', None, I, C.POINTER(U))
        api(gl, 'glBindTexture', None, U, U)
        api(gl, 'glTexParameteri', None, U, U, I)
        api(gl, 'glTexImage2D', None, U, I, I, I, I, I, U, U, V)
        api(gl, 'glGenFramebuffers', None, I, C.POINTER(U))
        api(gl, 'glBindFramebuffer', None, U, U)
        api(gl, 'glFramebufferTexture2D', None, U, U, U, U, I)
        api(gl, 'glCheckFramebufferStatus', U, U)
        api(gl, 'glViewport', None, I, I, I, I)
        api(gl, 'glVertexAttribPointer', None, U, I, U, C.c_ubyte, I, V)
        api(gl, 'glEnableVertexAttribArray', None, U)
        api(gl, 'glDrawArrays', None, U, I, I)
        api(gl, 'glFinish', None)
        api(gl, 'glPixelStorei', None, U, I)
        api(gl, 'glReadPixels', None, I, I, I, I, U, U, V)
        def eglok(name, value):
            error = egl.eglGetError()
            check(name, bool(value) and error == 0x3000, hex(error))
            return value
        def glok(name):
            error = gl.glGetError()
            check(name, error == 0, hex(error))
        display = eglok('EGL display', egl.eglGetDisplay(None))
        major, minor = I(), I()
        eglok('EGL initialize', egl.eglInitialize(display, C.byref(major), C.byref(minor)))
        result['egl_version'] = [major.value, minor.value]
        result['egl_vendor'] = (egl.eglQueryString(display, 0x3053) or b'').decode()
        eglok('EGL GLES API', egl.eglBindAPI(0x30a0))
        attrs = (I * 19)(0x3033, 1, 0x3040, 4, 0x3024, 8, 0x3023, 8,
                        0x3022, 8, 0x3021, 8, 0x3031, 0, 0x3032, 0,
                        0x3025, 0, 0x3038)
        config, count = V(), I()
        eglok('EGL RGBA8 configuration', egl.eglChooseConfig(display, attrs, C.byref(config), 1, C.byref(count)))
        check('one usable EGL configuration', count.value == 1, count.value)
        surface = eglok('EGL 8x8 pbuffer', egl.eglCreatePbufferSurface(display, config, (I * 5)(0x3057, WIDTH, 0x3056, HEIGHT, 0x3038)))
        context = eglok('EGL ES2 context', egl.eglCreateContext(display, config, None, (I * 3)(0x3098, 2, 0x3038)))
        eglok('EGL current context', egl.eglMakeCurrent(display, surface, surface, context))
        for label, enum in [('gl_vendor', 0x1f00), ('gl_renderer', 0x1f01), ('gl_version', 0x1f02), ('glsl_version', 0x8b8c)]:
            result[label] = (gl.glGetString(enum) or b'').decode()
        check('physical Adreno 650 renderer', 'Adreno' in result['gl_renderer'] and '650' in result['gl_renderer'], result['gl_renderer'])
        for cap in (0x0bd0, 0x0be2, 0x0b71, 0x0b44, 0x0c11, 0x809e, 0x80a0):
            gl.glDisable(cap)
        glok('disable dither blend depth cull scissor coverage')
        shaders = []
        for label, kind, source in [('VS', 0x8b31, VS), ('FS', 0x8b30, FS)]:
            shader = gl.glCreateShader(kind)
            text = C.c_char_p(source)
            gl.glShaderSource(shader, 1, C.byref(text), None)
            gl.glCompileShader(shader)
            status, log = I(), C.create_string_buffer(2048)
            gl.glGetShaderiv(shader, 0x8b81, C.byref(status))
            gl.glGetShaderInfoLog(shader, len(log), None, log)
            check(f'{label} compiles', status.value == 1, log.value.decode())
            shaders.append(shader)
        program = gl.glCreateProgram()
        for shader in shaders:
            gl.glAttachShader(program, shader)
        gl.glBindAttribLocation(program, 0, b'position')
        gl.glLinkProgram(program)
        status, log = I(), C.create_string_buffer(2048)
        gl.glGetProgramiv(program, 0x8b82, C.byref(status))
        gl.glGetProgramInfoLog(program, len(log), None, log)
        check('shader program links', status.value == 1, log.value.decode())
        gl.glUseProgram(program)
        location = gl.glGetUniformLocation(program, b'color')
        check('color uniform is active', location >= 0, location)
        gl.glUniform4f(location, *input_color)
        texture = U()
        gl.glGenTextures(1, C.byref(texture))
        gl.glBindTexture(0x0de1, texture)
        for param, value in [(0x2801, 0x2600), (0x2800, 0x2600), (0x2802, 0x812f), (0x2803, 0x812f)]:
            gl.glTexParameteri(0x0de1, param, value)
        initial = (C.c_ubyte * (WIDTH * HEIGHT * 4))(*([0xa5] * (WIDTH * HEIGHT * 4)))
        gl.glTexImage2D(0x0de1, 0, 0x1908, WIDTH, HEIGHT, 0, 0x1908, 0x1401, initial)
        framebuffer = U()
        gl.glGenFramebuffers(1, C.byref(framebuffer))
        gl.glBindFramebuffer(0x8d40, framebuffer)
        gl.glFramebufferTexture2D(0x8d40, 0x8ce0, 0x0de1, texture, 0)
        check('RGBA8 FBO complete', gl.glCheckFramebufferStatus(0x8d40) == 0x8cd5)
        gl.glViewport(0, 0, WIDTH, HEIGHT)
        vertices = (F * len(input_vertices))(*input_vertices)
        gl.glVertexAttribPointer(0, 4, 0x1406, 0, 0, vertices)
        gl.glEnableVertexAttribArray(0)
        glok('all draw setup is valid')
        gl.glDrawArrays(0x0004, 0, 3)
        gl.glFinish()
        glok('single triangle completes')
        pixels = (C.c_ubyte * (WIDTH * HEIGHT * 4))()
        gl.glPixelStorei(0x0d05, 1)
        gl.glReadPixels(0, 0, WIDTH, HEIGHT, 0x1908, 0x1401, pixels)
        glok('RGBA8 readback succeeds')
        raw = bytes(pixels)
        (out / 'rgba8.bin').write_bytes(raw)
        result['rgba8_sha256'] = hashlib.sha256(raw).hexdigest()
        result['rgba8_hex'] = raw.hex()
        result['changed_pixels'] = [{'x': x, 'y': y, 'rgba': list(raw[(y*WIDTH+x)*4:(y*WIDTH+x+1)*4])}
                                    for y in range(HEIGHT) for x in range(WIDTH)
                                    if raw[(y*WIDTH+x)*4:(y*WIDTH+x+1)*4] != bytes([0xa5]*4)]
        reference = case.get('physical_reference')
        result['reference_checked'] = reference is not None
        if reference:
            expected = bytes.fromhex(reference['rgba8_hex'])
            result['fixture_visible_sha256'] = hashlib.sha256(expected).hexdigest()
            result['pixel_differences'] = [
                {'x': x, 'y': y,
                 'actual': list(raw[(y * WIDTH + x) * 4:(y * WIDTH + x + 1) * 4]),
                 'expected': list(expected[(y * WIDTH + x) * 4:(y * WIDTH + x + 1) * 4])}
                for y in range(HEIGHT) for x in range(WIDTH)
                if raw[(y * WIDTH + x) * 4:(y * WIDTH + x + 1) * 4] != expected[(y * WIDTH + x) * 4:(y * WIDTH + x + 1) * 4]]
            check('visible pixels match saved reference', raw == expected,
                  {'actual': result['rgba8_sha256'], 'expected': result['fixture_visible_sha256']})
        result['passed'] = True
    except Exception:
        result['error'] = traceback.format_exc()
    finally:
        if egl and display:
            if context:
                egl.eglMakeCurrent(display, None, None, None)
                egl.eglDestroyContext(display, context)
            if surface:
                egl.eglDestroySurface(display, surface)
            egl.eglTerminate(display)
        result['elapsed_seconds'] = time.monotonic() - started
        (out / 'result.json').write_text(json.dumps(result, indent=2) + '\n')
        print(json.dumps(result, indent=2))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--case', default='baseline', help='case id; default retains the original baseline')
    parser.add_argument('--all-cases', action='store_true', help='run all cases into separate subdirectories')
    parser.add_argument('--cases-json', type=Path,
                        default=Path(__file__).parent / 'fixtures' / 'adreno-a650-physical-cases.json')
    args = parser.parse_args()
    manifest = json.loads(args.cases_json.read_text()) if args.cases_json.exists() else {'cases': [default_case()]}
    cases = manifest['cases']
    if args.all_cases:
        args.out.mkdir(parents=True, exist_ok=False)
        results = [run_case(case, args.out / case['id']) for case in cases]
        summary = {'schema': 'tb371fc-physical-gles-suite-v1',
                   'passed': all(x['passed'] for x in results),
                   'cases_json_sha256': hashlib.sha256(args.cases_json.read_bytes()).hexdigest() if args.cases_json.exists() else None,
                   'cases': [{'id': x['case_id'], 'passed': x['passed'], 'reference_checked': x.get('reference_checked', False),
                              'rgba8_sha256': x.get('rgba8_sha256'), 'elapsed_seconds': x['elapsed_seconds'],
                              'changed_pixel_count': len(x.get('changed_pixels', []))} for x in results]}
        (args.out / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
        print(json.dumps(summary, indent=2))
        return 0 if summary['passed'] else 1
    matches = [case for case in cases if case['id'] == args.case]
    if len(matches) != 1:
        parser.error(f'case {args.case!r} must appear exactly once in {args.cases_json}')
    return 0 if run_case(matches[0], args.out)['passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
