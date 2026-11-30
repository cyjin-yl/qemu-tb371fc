#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Bounded real-A650 VS/FS joint GLES3 probe with TF and program-binary reload.

Six exact-input cases exercise VS position/color arithmetic, smooth varying
interpolation (including unequal clip W), FS arithmetic/conditions, and RGBA8
stores. The second program is created from the saved binary, with uniforms
explicitly restored. No new physical success is implied by --offline-check.
"""
import argparse
import ctypes as C
import hashlib
import json
import math
import os
from pathlib import Path
import struct
import sys
import time
import traceback

WIDTH = HEIGHT = 8
FLOAT_TOLERANCE = 2.0 ** -20
VS = b"""#version 300 es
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
"""
FS = b"""#version 300 es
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
"""
POSITIONS = [(-1.0,-1.0),(1.0,-1.0),(-1.0,1.0)]
COLORS_A = [(0.125,0.25,0.5),(0.625,0.125,0.25),(0.25,0.75,0.125)]
COLORS_B = [(0.75,0.125,0.25),(0.125,0.625,0.875),(0.5,0.25,0.125)]
TF_NAMES = [b'capture_position',b'v_color',b'v_gate']
FORMATS = [('rgba8',0x8058,0x1908,0x1401,1),
           ('rgba32f',0x8814,0x1908,0x1406,4),
           ('rgba32ui',0x8d70,0x8d99,0x1405,4)]
OUTPUT_SWIZZLES = {'rgba8':(0,1,2,3), 'rgba32f':(3,2,1,0), 'rgba32ui':(1,0,3,2)}
EXPECTED_COVERAGE = {'identity':28, 'vertex_transform':6, 'varying_inputs':28,
                     'fragment_uniforms':28, 'combined_reflection':10, 'perspective_w':28}

def f32(x):
    return struct.unpack('<f',struct.pack('<f',x))[0]

def u32(x):
    return struct.unpack('<I',struct.pack('<f',x))[0]

def sha(data):
    return hashlib.sha256(data).hexdigest()

def canonical_export_bits(data, attachment):
    """Undo each MRT's distinct, exact component permutation."""
    result=bytearray()
    for offset in range(0,len(data),16):
        words=struct.unpack_from('<4I',data,offset);canonical=[0]*4
        for output,source in enumerate(OUTPUT_SWIZZLES[attachment]):
            canonical[source]=words[output]
        result.extend(struct.pack('<4I',*canonical))
    return bytes(result)

def cases():
    base = dict(scale=[1.0,1.0], offset=[0.0,0.0],
                colors=COLORS_A, gates=[0.0,1.0,0.5], clip_w=[1.0,1.0,1.0],
                vertex_gain=[1.0]*3, vertex_bias=[0.0]*3,
                fragment_gain=[0.75,0.5,0.75], fragment_bias=0.0625,
                threshold=0.421875)
    changes = [
        ('identity',{}),
        ('vertex_transform',dict(scale=[0.5,0.5],offset=[-0.25,0.25])),
        ('varying_inputs',dict(colors=COLORS_B,gates=[1.0,0.25,0.0],threshold=0.4296875)),
        ('fragment_uniforms',dict(fragment_gain=[0.5,0.875,0.625],
                                  fragment_bias=0.03125,threshold=0.609375)),
        ('combined_reflection',dict(scale=[-0.5,0.5],offset=[0.25,-0.25],
                                   colors=COLORS_B,gates=[1.0,0.25,0.0],
                                   vertex_gain=[0.5,0.75,0.5],
                                   vertex_bias=[0.125,0.03125,0.25],
                                   fragment_gain=[0.75,0.5,0.875],
                                   fragment_bias=0.015625)),
        ('perspective_w',dict(clip_w=[1.0,2.0,4.0])),
    ]
    return [dict(base, id=name, **update) for name,update in changes]

def vertex_bytes(case):
    values=[]
    for i in range(3):
        values += list(POSITIONS[i])+list(case['colors'][i])+[
            case['gates'][i],case['clip_w'][i]]
    return struct.pack('<21f',*values)

def expected(case, perspective=True):
    """Analytic oracle; not physical evidence and never substituted for readback."""
    vertices=[]
    for i in range(3):
        p=[f32(f32(POSITIONS[i][j]*case['scale'][j])+case['offset'][j]) for j in range(2)]
        w=case['clip_w'][i]
        clip=[f32(p[0]*w),f32(p[1]*w),0.0,w]
        color=[f32(f32(case['colors'][i][j]*case['vertex_gain'][j])+case['vertex_bias'][j])
               for j in range(3)]
        vertices.append(clip+color+[case['gates'][i]])
    tf=struct.pack('<24f',*(x for vertex in vertices for x in vertex))
    window=[((v[0]/v[3]+1)*4,(v[1]/v[3]+1)*4) for v in vertices]
    def edge(a,b,p):
        return (b[0]-a[0])*(p[1]-a[1])-(b[1]-a[1])*(p[0]-a[0])
    area=edge(window[0],window[1],window[2])
    order=[0,1,2] if area>0 else [0,2,1]
    raw={name:bytearray([0xa5]*(WIDTH*HEIGHT*4*size)) for name,_,_,_,size in FORMATS}
    pixels=[]; branches=[0,0]
    for y in range(HEIGHT):
        for x in range(WIDTH):
            p=(x+0.5,y+0.5);inside=True
            for a,b in zip(order,order[1:]+order[:1]):
                v=edge(window[a],window[b],p)
                dx,dy=window[b][0]-window[a][0],window[b][1]-window[a][1]
                if v<0 or (v==0 and not(dy<0 or (dy==0 and dx>0))):
                    inside=False;break
            if not inside:
                continue
            lam=[edge(window[1],window[2],p)/area,
                 edge(window[2],window[0],p)/area,
                 edge(window[0],window[1],p)/area]
            weights=[lam[i]/(vertices[i][3] if perspective else 1.0) for i in range(3)]
            divisor=sum(weights)
            interp=[f32(sum(weights[i]*vertices[i][j] for i in range(3))/divisor)
                    for j in range(4,8)]
            t=[f32(f32(interp[j]*case['fragment_gain'][j])+case['fragment_bias'])
               for j in range(3)]
            low=interp[3]<case['threshold'];branches[0 if low else 1]+=1
            rgb=([f32(f32(t[0]*0.5)+0.125),t[1],f32(1.0-t[2])] if low else
                 [f32(1.0-t[0]),f32(f32(t[1]*0.5)+0.25),t[2]])
            values=rgb+[f32(0.5+f32(0.25*interp[3]))]
            normalized=[0 if v<=0 else 255 if v>=1 else
                        math.floor(v/float.fromhex('0x1.0101p-8')+0.5) for v in values]
            n=y*WIDTH+x
            raw['rgba8'][n*4:n*4+4]=bytes(normalized)
            for target in ['rgba32f','rgba32ui']:
                words=struct.pack('<4f',*(values[k] for k in OUTPUT_SWIZZLES[target]))
                raw[target][n*16:n*16+16]=words
            pixels.append(dict(x=x,y=y,rgba=normalized,f32_words=[f'{u32(v):08x}' for v in values],
                               varying=interp,branch='low' if low else 'high'))
    return dict(transform_feedback=tf, raw={k:bytes(v) for k,v in raw.items()},
                pixels=pixels,branch_counts=branches,window_positions=window,
                clip_positions=[v[:4] for v in vertices])

class Probe:
    def __init__(self,out):
        self.out=out
        self.result=dict(schema='a650-joint-vsfs-physical-v1',success=False,
                         physical_execution=False,physical_context_created=False,draw_calls_completed=0,
                         probe_sha256=sha(Path(__file__).read_bytes()),
                         pid=os.getpid(),checks=[],cases=[],vs=VS.decode(),fs=FS.decode(),
                         width=WIDTH,height=HEIGHT,float_reference_tolerance=FLOAT_TOLERANCE,
                         output_swizzles=OUTPUT_SWIZZLES,
                         scope='Bounded real vendor GLES VS/FS execution and binary reload; no claim of all shader features, QEMU support, complete Android graphics, or driver compilation avoidance.')
        self.egl=self.gl=None
        self.display=self.surface=self.context=None
        self.started=time.monotonic()
    def check(self,name,passed,detail=None,fatal=True):
        self.result['checks'].append(dict(name=name,passed=bool(passed),detail=detail))
        if not passed and fatal:
            raise RuntimeError((name,detail))
    def glcheck(self,name):
        err=self.gl.glGetError()
        self.check(name,err==0,hex(err))
    def eglcheck(self,name,value):
        err=self.egl.eglGetError()
        self.check(name,bool(value) and err==0x3000,hex(err))
        return value
    def setup(self):
        self.check('little endian input words',sys.byteorder=='little')
        self.egl=C.CDLL('/system/lib64/libEGL.so')
        self.gl=C.CDLL('/system/lib64/libGLESv2.so')
        V,I,U,F,S=C.c_void_p,C.c_int,C.c_uint,C.c_float,C.c_ssize_t
        def api(lib,name,rt,args):
            fn=getattr(lib,name);fn.restype=rt;fn.argtypes=args
        for name,rt,args in [
            ('eglGetDisplay',V,[V]),('eglInitialize',U,[V,C.POINTER(I),C.POINTER(I)]),
            ('eglBindAPI',U,[U]),('eglChooseConfig',U,[V,C.POINTER(I),C.POINTER(V),I,C.POINTER(I)]),
            ('eglCreatePbufferSurface',V,[V,V,C.POINTER(I)]),
            ('eglCreateContext',V,[V,V,V,C.POINTER(I)]),('eglMakeCurrent',U,[V,V,V,V]),
            ('eglGetError',I,[]),('eglDestroyContext',U,[V,V]),('eglDestroySurface',U,[V,V]),
            ('eglTerminate',U,[V])]:api(self.egl,name,rt,args)
        for name,rt,args in [
            ('glGetString',C.c_char_p,[U]),('glGetIntegerv',None,[U,C.POINTER(I)]),('glGetError',U,[]),
            ('glDisable',None,[U]),('glCreateShader',U,[U]),('glShaderSource',None,[U,I,C.POINTER(C.c_char_p),C.POINTER(I)]),
            ('glCompileShader',None,[U]),('glGetShaderiv',None,[U,U,C.POINTER(I)]),
            ('glGetShaderInfoLog',None,[U,I,C.POINTER(I),C.c_char_p]),('glDeleteShader',None,[U]),
            ('glCreateProgram',U,[]),('glAttachShader',None,[U,U]),('glProgramParameteri',None,[U,U,I]),
            ('glTransformFeedbackVaryings',None,[U,I,C.POINTER(C.c_char_p),U]),
            ('glGetTransformFeedbackVarying',None,[U,U,I,C.POINTER(I),C.POINTER(I),C.POINTER(U),C.c_char_p]),
            ('glLinkProgram',None,[U]),('glGetProgramiv',None,[U,U,C.POINTER(I)]),
            ('glGetProgramInfoLog',None,[U,I,C.POINTER(I),C.c_char_p]),('glDeleteProgram',None,[U]),
            ('glGetProgramBinary',None,[U,I,C.POINTER(I),C.POINTER(U),V]),
            ('glProgramBinary',None,[U,U,V,I]),('glUseProgram',None,[U]),
            ('glGetUniformLocation',I,[U,C.c_char_p]),('glGetAttribLocation',I,[U,C.c_char_p]),
            ('glGetFragDataLocation',I,[U,C.c_char_p]),
            ('glUniform1f',None,[I,F]),('glUniform2f',None,[I,F,F]),('glUniform3f',None,[I,F,F,F]),
            ('glGenVertexArrays',None,[I,C.POINTER(U)]),('glBindVertexArray',None,[U]),
            ('glGenBuffers',None,[I,C.POINTER(U)]),('glBindBuffer',None,[U,U]),
            ('glBufferData',None,[U,S,V,U]),('glVertexAttribPointer',None,[U,I,U,C.c_ubyte,I,V]),
            ('glEnableVertexAttribArray',None,[U]),('glBindBufferBase',None,[U,U,U]),
            ('glMapBufferRange',V,[U,S,S,U]),('glUnmapBuffer',C.c_ubyte,[U]),
            ('glGenTransformFeedbacks',None,[I,C.POINTER(U)]),('glBindTransformFeedback',None,[U,U]),
            ('glBeginTransformFeedback',None,[U]),('glEndTransformFeedback',None,[]),
            ('glGenTextures',None,[I,C.POINTER(U)]),('glBindTexture',None,[U,U]),('glTexParameteri',None,[U,U,I]),
            ('glTexImage2D',None,[U,I,I,I,I,I,U,U,V]),('glGenFramebuffers',None,[I,C.POINTER(U)]),
            ('glBindFramebuffer',None,[U,U]),('glFramebufferTexture2D',None,[U,U,U,U,I]),
            ('glCheckFramebufferStatus',U,[U]),('glDrawBuffers',None,[I,C.POINTER(U)]),
            ('glReadBuffer',None,[U]),('glViewport',None,[I,I,I,I]),('glDrawArrays',None,[U,I,I]),
            ('glFinish',None,[]),('glPixelStorei',None,[U,I]),('glReadPixels',None,[I,I,I,I,U,U,V])
        ]:api(self.gl,name,rt,args)
        eg=self.eglcheck;e=self.egl;g=self.gl
        self.display=eg('display',e.eglGetDisplay(None))
        major,minor=I(),I()
        eg('EGL initialize',e.eglInitialize(self.display,C.byref(major),C.byref(minor)))
        eg('bind GLES',e.eglBindAPI(0x30a0))
        attrs=(I*19)(0x3033,1,0x3040,0x40,0x3024,8,0x3023,8,0x3022,8,0x3021,8,0x3031,0,0x3032,0,0x3025,0,0x3038)
        config,count=V(),I()
        eg('ES3 config',e.eglChooseConfig(self.display,attrs,C.byref(config),1,C.byref(count)))
        self.check('usable config',count.value==1)
        self.surface=eg('pbuffer',e.eglCreatePbufferSurface(self.display,config,(I*5)(0x3057,WIDTH,0x3056,HEIGHT,0x3038)))
        self.context=eg('ES3 context',e.eglCreateContext(self.display,config,None,(I*3)(0x3098,3,0x3038)))
        eg('make current',e.eglMakeCurrent(self.display,self.surface,self.surface,self.context))
        for key,enum in [('vendor',0x1f00),('renderer',0x1f01),('version',0x1f02),('glsl',0x8b8c),('extensions',0x1f03)]:
            self.result[key]=(g.glGetString(enum) or b'').decode()
        self.check('physical A650 renderer','Adreno' in self.result['renderer'] and '650' in self.result['renderer'],self.result['renderer'])
        self.result['physical_context_created']=True
        self.check('float target support','GL_EXT_color_buffer_float' in self.result['extensions'])
        for cap in [0x0bd0,0x0be2,0x0b71,0x0b44,0x0c11,0x809e,0x80a0,0x8c89]:
            g.glDisable(cap)
        g.glPixelStorei(0x0d05,1);g.glPixelStorei(0x0cf5,1)
        limits={}
        for name,enum in [('draw_buffers',0x8824),('tf_interleaved_components',0x8c8a),('program_binary_formats',0x87fe)]:
            v=I();g.glGetIntegerv(enum,C.byref(v));limits[name]=v.value
        self.result['limits']=limits
        self.check('MRT and TF limits',limits['draw_buffers']>=3 and limits['tf_interleaved_components']>=8 and limits['program_binary_formats']>0,limits)
        self.vao=U();g.glGenVertexArrays(1,C.byref(self.vao));g.glBindVertexArray(self.vao)
        self.buffers=(U*2)();g.glGenBuffers(2,self.buffers)
        self.tf_object=U();g.glGenTransformFeedbacks(1,C.byref(self.tf_object));g.glBindTransformFeedback(0x8e22,self.tf_object)
        self.fb=U();g.glGenFramebuffers(1,C.byref(self.fb));g.glBindFramebuffer(0x8d40,self.fb)
        self.textures=(U*3)();g.glGenTextures(3,self.textures)
        for i,(_,internal,fmt,typ,size) in enumerate(FORMATS):
            g.glBindTexture(0x0de1,self.textures[i])
            for par,value in [(0x2801,0x2600),(0x2800,0x2600),(0x2802,0x812f),(0x2803,0x812f)]:
                g.glTexParameteri(0x0de1,par,value)
            g.glTexImage2D(0x0de1,0,internal,WIDTH,HEIGHT,0,fmt,typ,None)
            g.glFramebufferTexture2D(0x8d40,0x8ce0+i,0x0de1,self.textures[i],0)
        g.glDrawBuffers(3,(U*3)(0x8ce0,0x8ce1,0x8ce2))
        status=g.glCheckFramebufferStatus(0x8d40)
        self.check('FBO complete',status==0x8cd5,hex(status));self.glcheck('setup GL errors')

    def link_status(self,program,label):
        ok=C.c_int();log=C.create_string_buffer(8192)
        self.gl.glGetProgramiv(program,0x8b82,C.byref(ok))
        self.gl.glGetProgramInfoLog(program,len(log),None,log)
        error=self.gl.glGetError()
        self.check(label+' GL errors',error==0,hex(error),fatal=False)
        self.check(label,ok.value==1 and error==0,dict(link_status=ok.value,
                   gl_error=hex(error),log=log.value.decode(errors='replace')))

    def compile(self):
        g=self.gl;p=g.glCreateProgram();shaders=[]
        for label,kind,source in [('VS',0x8b31,VS),('FS',0x8b30,FS)]:
            shader=g.glCreateShader(kind);text=C.c_char_p(source)
            g.glShaderSource(shader,1,C.byref(text),None);g.glCompileShader(shader)
            ok=C.c_int();log=C.create_string_buffer(8192)
            g.glGetShaderiv(shader,0x8b81,C.byref(ok));g.glGetShaderInfoLog(shader,len(log),None,log)
            error=g.glGetError()
            self.check(label+' compile GL errors',error==0,hex(error),fatal=False)
            self.check(label+' compile',ok.value==1 and error==0,
                       dict(compile_status=ok.value,gl_error=hex(error),log=log.value.decode(errors='replace')))
            g.glAttachShader(p,shader);shaders.append(shader)
        g.glProgramParameteri(p,0x8257,1)
        g.glTransformFeedbackVaryings(p,3,(C.c_char_p*3)(*TF_NAMES),0x8c8c)
        g.glLinkProgram(p);self.link_status(p,'source link')
        for shader in shaders:g.glDeleteShader(shader)
        return p

    def bindings(self,p,phase):
        g=self.gl;uniforms={}
        for name in ['u_scale','u_offset','u_vertex_gain','u_vertex_bias',
                     'u_fragment_gain','u_fragment_bias','u_threshold']:
            uniforms[name]=g.glGetUniformLocation(p,name.encode())
            self.check(phase+' uniform '+name,uniforms[name]>=0,uniforms[name])
        attributes={name:g.glGetAttribLocation(p,name.encode()) for name in
                    ['a_position','a_color','a_gate','a_w']}
        self.check(phase+' attribute layout',list(attributes.values())==[0,1,2,3],attributes)
        outputs={name:g.glGetFragDataLocation(p,name.encode()) for name in
                 ['rgba8_color','float_color','bit_color']}
        self.check(phase+' fragment output layout',list(outputs.values())==[0,1,2],outputs)
        count,mode=C.c_int(),C.c_int()
        g.glGetProgramiv(p,0x8c83,C.byref(count));g.glGetProgramiv(p,0x8c7f,C.byref(mode))
        feedback=[]
        for i in range(max(0,min(count.value,16))):
            name=C.create_string_buffer(256);length,size,typ=C.c_int(),C.c_int(),C.c_uint()
            g.glGetTransformFeedbackVarying(p,i,len(name),C.byref(length),C.byref(size),C.byref(typ),name)
            feedback.append(dict(name=name.value.decode(),size=size.value,type=hex(typ.value)))
        self.check(phase+' TF layout',count.value==3 and mode.value==0x8c8c and
                   [x['name'] for x in feedback]==[x.decode() for x in TF_NAMES] and
                   [x['size'] for x in feedback]==[1,1,1] and
                   [x['type'] for x in feedback]==['0x8b52','0x8b51','0x1406'],feedback)
        self.glcheck(phase+' bindings GL errors')
        self.result.setdefault('bindings',{})[phase]=dict(attributes=attributes,fragment_outputs=outputs,uniforms=uniforms,transform_feedback=feedback)
        return uniforms

    def binary(self,p,name):
        length=C.c_int();self.gl.glGetProgramiv(p,0x8741,C.byref(length))
        self.check(name+' binary size',0<length.value<=16*1024*1024,length.value)
        buf=(C.c_ubyte*length.value)();size,fmt=C.c_int(),C.c_uint()
        self.gl.glGetProgramBinary(p,length.value,C.byref(size),C.byref(fmt),buf)
        self.glcheck(name+' binary retrieval')
        self.check(name+' binary returned length',0<size.value<=length.value,size.value)
        data=bytes(buf[:size.value]);(self.out/name).write_bytes(data)
        return data,fmt.value

    def render(self,p,uniforms,case,phase):
        g=self.gl;tag=phase+'/'+case['id'];out=self.out/phase/case['id'];out.mkdir(parents=True)
        ref=expected(case);vdata=vertex_bytes(case)
        (out/'vertices.bin').write_bytes(vdata)
        g.glUseProgram(p)
        for name in ['scale','offset']:g.glUniform2f(uniforms['u_'+name],*case[name])
        for name in ['vertex_gain','vertex_bias','fragment_gain']:g.glUniform3f(uniforms['u_'+name],*case[name])
        for name in ['fragment_bias','threshold']:g.glUniform1f(uniforms['u_'+name],case[name])
        g.glBindVertexArray(self.vao);g.glBindBuffer(0x8892,self.buffers[0])
        vertex_buf=C.create_string_buffer(vdata);g.glBufferData(0x8892,len(vdata),vertex_buf,0x88e4)
        for index,size,offset in [(0,2,0),(1,3,8),(2,1,20),(3,1,24)]:
            g.glVertexAttribPointer(index,size,0x1406,0,28,C.c_void_p(offset));g.glEnableVertexAttribArray(index)
        sentinel=bytes([0xa5]*96);tfbuf=C.create_string_buffer(sentinel)
        g.glBindTransformFeedback(0x8e22,self.tf_object);g.glBindBuffer(0x8c8e,self.buffers[1])
        g.glBufferData(0x8c8e,96,tfbuf,0x88e1);g.glBindBufferBase(0x8c8e,0,self.buffers[1])
        g.glBindFramebuffer(0x8d40,self.fb)
        for i,(_,internal,fmt,typ,size) in enumerate(FORMATS):
            g.glBindTexture(0x0de1,self.textures[i])
            data=(C.c_ubyte*(WIDTH*HEIGHT*4*size))(*([0xa5]*(WIDTH*HEIGHT*4*size)))
            g.glTexImage2D(0x0de1,0,internal,WIDTH,HEIGHT,0,fmt,typ,data)
        g.glViewport(0,0,WIDTH,HEIGHT);self.glcheck(tag+' pre-draw')
        g.glBeginTransformFeedback(4);g.glDrawArrays(4,0,3);g.glEndTransformFeedback()
        g.glFinish();self.glcheck(tag+' draw')
        self.result['physical_execution']=True
        self.result['draw_calls_completed']+=1
        g.glBindBuffer(0x8c8e,self.buffers[1])
        ptr=g.glMapBufferRange(0x8c8e,0,96,1)
        self.check(tag+' TF mapping',bool(ptr));self.glcheck(tag+' TF map errors')
        tf=C.string_at(ptr,96)
        self.check(tag+' TF unmap',g.glUnmapBuffer(0x8c8e)==1);self.glcheck(tag+' TF unmap errors')
        (out/'transform-feedback.bin').write_bytes(tf)
        raw={}
        for i,(name,_,fmt,typ,size) in enumerate(FORMATS):
            g.glReadBuffer(0x8ce0+i);buf=(C.c_ubyte*(WIDTH*HEIGHT*4*size))()
            g.glReadPixels(0,0,WIDTH,HEIGHT,fmt,typ,buf);self.glcheck(tag+' '+name+' readback')
            raw[name]=bytes(buf);(out/(name+'.bin')).write_bytes(raw[name])
        covered={(p['x'],p['y']) for p in ref['pixels']}
        max_error=0.0;bad_floats=[];background_ok=True
        for y in range(HEIGHT):
            for x in range(WIDTH):
                offset=(y*WIDTH+x)*16
                if (x,y) not in covered:
                    background_ok &= raw['rgba32f'][offset:offset+16]==bytes([0xa5]*16)
                    continue
                values=struct.unpack_from('<4f',raw['rgba32f'],offset)
                wanted=struct.unpack_from('<4f',ref['raw']['rgba32f'],offset)
                for channel,(actual,target) in enumerate(zip(values,wanted)):
                    error=abs(actual-target)
                    if not math.isfinite(actual) or error>FLOAT_TOLERANCE:
                        bad_floats.append(dict(x=x,y=y,channel=channel,actual=actual,expected=target))
                    if math.isfinite(error):max_error=max(max_error,error)
        tf_ok=tf==ref['transform_feedback']
        canonical_f32=canonical_export_bits(raw['rgba32f'],'rgba32f')
        canonical_u32=canonical_export_bits(raw['rgba32ui'],'rgba32ui')
        bits_ok=canonical_f32==canonical_u32
        rgba_ok=raw['rgba8']==ref['raw']['rgba8']
        float_ok=background_ok and not bad_floats
        for label,ok in [('exact VS transform feedback',tf_ok),('FS float/bits exact agreement after inverse permutation',bits_ok),
                         ('analytic FS reference',float_ok),('exact RGBA8 and untouched pixels',rgba_ok)]:
            self.check(tag+' '+label,ok,fatal=False)
        detail=dict(id=case['id'],phase=phase,inputs=case,
                    input_f32_words=[f'{v:08x}' for v in struct.unpack('<21I',vdata)],
                    vertex_sha256=sha(vdata),reference_scope='analytic, not hardware capture',
                    covered_pixels=len(covered),reference_branch_counts=ref['branch_counts'],
                    reference_clip_positions=ref['clip_positions'],
                    expected_transform_feedback_hex=ref['transform_feedback'].hex(),
                    transform_feedback_hex=tf.hex(),transform_feedback_exact=tf_ok,
                    max_float_error=max_error,bad_float_samples=bad_floats,
                    float_reference_passed=float_ok,float_bit_exports_equal_after_inverse_permutation=bits_ok,
                    output_swizzles=OUTPUT_SWIZZLES,
                    rgba8_reference_passed=rgba_ok,reference_pixels=ref['pixels'],
                    attachments={k:dict(bytes=len(v),sha256=sha(v),hex=v.hex()) for k,v in raw.items()})
        if case['id']=='perspective_w':
            linear=expected(case,perspective=False)
            differing=sum(a!=b for a,b in zip(ref['raw']['rgba8'],linear['raw']['rgba8']))
            detail['screen_linear_rgba8_differing_channels']=differing
            detail['screen_linear_rgba8_hex']=linear['raw']['rgba8'].hex()
            self.check(tag+' perspective distinguishes screen-linear',differing>0, differing)
            self.check(tag+' actual rejects screen-linear output',raw['rgba8']!=linear['raw']['rgba8'],fatal=False)
        (out/'result.json').write_text(json.dumps(detail,indent=2)+'\n')
        self.result['cases'].append(detail)
        return tf,raw

    def run(self):
        try:
            self.setup();g=self.gl
            original=self.compile();uniforms=self.bindings(original,'source')
            first={case['id']:self.render(original,uniforms,case,'source') for case in cases()}
            binary,format_=self.binary(original,'program.bin')
            self.result['program_binary']=dict(bytes=len(binary),format=hex(format_),sha256=sha(binary))
            # The original is unbound/deleted. Reload is a distinct program object.
            g.glUseProgram(0);g.glDeleteProgram(original)
            restored=g.glCreateProgram();g.glProgramParameteri(restored,0x8257,1)
            buf=C.create_string_buffer(binary);g.glProgramBinary(restored,format_,buf,len(binary))
            self.link_status(restored,'binary reload')
            uniforms=self.bindings(restored,'binary')
            self.result['reload_input_sha256']=sha(binary)
            for case in cases():
                current=self.render(restored,uniforms,case,'binary')
                self.check('source/binary byte identity '+case['id'],current==first[case['id']],fatal=False)
            saved,fmt=self.binary(restored,'reloaded-program.bin')
            self.result['reloaded_program_binary']=dict(bytes=len(saved),format=hex(fmt),sha256=sha(saved),
                                                        same_bytes_as_original=saved==binary)
            g.glUseProgram(0);g.glDeleteProgram(restored);self.glcheck('program cleanup')
            self.result['success']=all(c['passed'] for c in self.result['checks'])
        except Exception:
            self.result['error']=traceback.format_exc()
        finally:
            if self.egl and self.display:
                if self.context:
                    self.egl.eglMakeCurrent(self.display,None,None,None)
                    self.egl.eglDestroyContext(self.display,self.context)
                if self.surface:self.egl.eglDestroySurface(self.display,self.surface)
                self.egl.eglTerminate(self.display)
            self.result['elapsed_seconds']=round(time.monotonic()-self.started,6)
            (self.out/'result.json').write_text(json.dumps(self.result,indent=2)+'\n')
            print(json.dumps({k:v for k,v in self.result.items() if k not in
                              ['checks','cases','extensions','vs','fs']},indent=2))
        return 0 if self.result['success'] else 1

def offline_check(out):
    out.mkdir(parents=True,exist_ok=False)
    records=[]
    for case in cases():
        ref=expected(case);data=vertex_bytes(case)
        assert len(data)==84 and len(ref['transform_feedback'])==96
        assert len(ref['pixels'])==EXPECTED_COVERAGE[case['id']] and all(ref['branch_counts'])
        assert canonical_export_bits(ref['raw']['rgba32f'],'rgba32f')==canonical_export_bits(ref['raw']['rgba32ui'],'rgba32ui')
        assert ref['raw']['rgba32f']!=ref['raw']['rgba32ui']
        assert all(0<=b<=255 for b in ref['raw']['rgba8'])
        minimum_gate=min(abs(p['varying'][3]-case['threshold']) for p in ref['pixels'])
        step=float.fromhex('0x1.0101p-8');minimum_quantization=1.0
        for pixel in ref['pixels']:
            for word in pixel['f32_words']:
                v=struct.unpack('<f',struct.pack('<I',int(word,16)))[0]
                if 0<v<1:
                    k=round(v/step-0.5)
                    minimum_quantization=min(minimum_quantization,abs(v-(k+0.5)*step))
        assert minimum_gate>4*FLOAT_TOLERANCE
        assert minimum_quantization>4*FLOAT_TOLERANCE
        records.append(dict(id=case['id'],inputs=case,covered_pixels=len(ref['pixels']),
                            branch_counts=ref['branch_counts'],
                            minimum_branch_threshold_distance=minimum_gate,
                            minimum_quantization_boundary_distance=minimum_quantization,
                            vertex_words=[f'{v:08x}' for v in struct.unpack('<21I',data)],
                            expected_clip_positions=ref['clip_positions'],
                            expected_vs_sha256=sha(ref['transform_feedback']),
                            expected_rgba8_sha256=sha(ref['raw']['rgba8'])))
    p=cases()[-1]
    a,b=expected(p),expected(p,perspective=False)
    assert a['raw']['rgba8']!=b['raw']['rgba8']
    assert len(set(r['expected_rgba8_sha256'] for r in records))==len(records)
    report=dict(schema='a650-joint-vsfs-offline-check-v1',passed=True,physical_execution=False,
                source_sha256=sha(Path(__file__).read_bytes()),
                scope='Python/analytic-input checks only; EGL/GLES loading, shader compile/link, transform feedback, actual readback and binary reload have not run.',
                cases=records,perspective_distinguishes_screen_linear=True,
                output_swizzles=OUTPUT_SWIZZLES,distinct_mrt_exports=True)
    (out/'vertex.glsl').write_bytes(VS);(out/'fragment.glsl').write_bytes(FS)
    (out/'result.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report,indent=2));return 0

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--out',type=Path,required=True)
    ap.add_argument('--offline-check',action='store_true',
                    help='Check inputs/reference math only; never claim physical execution')
    args=ap.parse_args()
    if args.offline_check:return offline_check(args.out)
    args.out.mkdir(parents=True,exist_ok=False)
    (args.out/'vertex.glsl').write_bytes(VS);(args.out/'fragment.glsl').write_bytes(FS)
    return Probe(args.out).run()

if __name__=='__main__':
    raise SystemExit(main())
