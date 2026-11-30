#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Bounded A650 ES3 highp/MRT precision experiment with original driver.
Five reference plus 319 boundary 1x1 draws export a uniform to RGBA8, RGBA32F and RGBA32UI in the
same fragment invocation; record all readbacks and the retrievable program.
The driver program binary is evidence, not assumed to be raw IR3.
"""
import argparse,ctypes as C,hashlib,json,os,struct,time,traceback
from pathlib import Path
VS = b"""#version 300 es
precision highp float;
const vec2 p[3] = vec2[3](vec2(-1.,-1.),vec2(3.,-1.),vec2(-1.,3.));
void main(){gl_Position=vec4(p[gl_VertexID],0.,1.);}
"""
FS = b"""#version 300 es
precision highp float;
precision highp int;
uniform highp vec4 color;
layout(location=0) out highp vec4 unorm_color;
layout(location=1) out highp vec4 float_color;
layout(location=2) out highp uvec4 bit_color;
void main(){unorm_color=color;float_color=color;bit_color=floatBitsToUint(color);}
"""
ORIGINAL_CASES = [
("fractional_color",[0x3dcccccd,0x3f000000,0x3f666666,0x3f400000]),
("half_color",[0x3f000000]*4),
("quant_base",[0x3e99999a,0x3f333333,0x3c20a0a1,0x3f7f7f7f]),
("quant_prev_ulp",[0x3e999999,0x3f333332,0x3c20a0a0,0x3f7f7f7e]),
("quant_next_ulp",[0x3e99999b,0x3f333334,0x3c20a0a2,0x3f7f7f80])]
SCALARS=[]
for k in range(255):
 center=struct.unpack('<I',struct.pack('<f',(k+0.5)/255.0))[0]
 for delta in [-2,-1,0,1,2]:SCALARS.append({'boundary':k,'ulp_delta':delta,'word':center+delta})
SCALARS.append({'boundary':None,'ulp_delta':None,'word':0})
CASES=ORIGINAL_CASES+[(f'boundary_pack_{i//4:03d}',[r['word'] for r in SCALARS[i:i+4]]) for i in range(0,len(SCALARS),4)]
def digest(b):return hashlib.sha256(b).hexdigest()
def main():
 ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--out',type=Path,required=True);args=ap.parse_args()
 out=args.out;out.mkdir(parents=True,exist_ok=False)
 started=time.monotonic();result={'schema':'a650-es3-highp-mrt-boundaries-v1','success':False,'scope':'actual vendor GLES3; simultaneous highp outputs, raw program binary not yet decoded','probe_sha256':digest(Path(__file__).read_bytes()),'vs':VS.decode(),'fs':FS.decode(),'pid':os.getpid(),'boundary_scalars':SCALARS,'reference_case_count':len(ORIGINAL_CASES),'checks':[]}
 egl=gl=display=surface=context=None
 def check(name,ok,detail=None):
  result['checks'].append({'name':name,'passed':bool(ok),'detail':detail})
  if not ok:raise RuntimeError(str((name,detail)))
 try:
  egl=C.CDLL('/system/lib64/libEGL.so');gl=C.CDLL('/system/lib64/libGLESv2.so');V,I,U,F=C.c_void_p,C.c_int,C.c_uint,C.c_float
  def api(lib,name,restype,*args):
   f=getattr(lib,name);f.restype=restype;f.argtypes=args;return f
  for name,rt,args0 in [
   ('eglGetDisplay',V,[V]),('eglInitialize',U,[V,C.POINTER(I),C.POINTER(I)]),('eglBindAPI',U,[U]),
   ('eglChooseConfig',U,[V,C.POINTER(I),C.POINTER(V),I,C.POINTER(I)]),
   ('eglCreatePbufferSurface',V,[V,V,C.POINTER(I)]),('eglCreateContext',V,[V,V,V,C.POINTER(I)]),
   ('eglMakeCurrent',U,[V,V,V,V]),('eglGetError',I,[]),('eglDestroyContext',U,[V,V]),
   ('eglDestroySurface',U,[V,V]),('eglTerminate',U,[V]),('eglQueryString',C.c_char_p,[V,I])]:api(egl,name,rt,*args0)
  for name,rt,args0 in [
   ('glGetString',C.c_char_p,[U]),('glGetIntegerv',None,[U,C.POINTER(I)]),('glGetError',U,[]),
   ('glDisable',None,[U]),('glCreateShader',U,[U]),('glShaderSource',None,[U,I,C.POINTER(C.c_char_p),C.POINTER(I)]),
   ('glCompileShader',None,[U]),('glGetShaderiv',None,[U,U,C.POINTER(I)]),
   ('glGetShaderInfoLog',None,[U,I,C.POINTER(I),C.c_char_p]),('glCreateProgram',U,[]),
   ('glAttachShader',None,[U,U]),('glProgramParameteri',None,[U,U,I]),('glLinkProgram',None,[U]),
   ('glGetProgramiv',None,[U,U,C.POINTER(I)]),('glGetProgramInfoLog',None,[U,I,C.POINTER(I),C.c_char_p]),
   ('glGetProgramBinary',None,[U,I,C.POINTER(I),C.POINTER(U),V]),('glUseProgram',None,[U]),
   ('glGetUniformLocation',I,[U,C.c_char_p]),('glUniform4f',None,[I,F,F,F,F]),
   ('glGenTextures',None,[I,C.POINTER(U)]),('glBindTexture',None,[U,U]),('glTexParameteri',None,[U,U,I]),
   ('glTexImage2D',None,[U,I,I,I,I,I,U,U,V]),('glGenFramebuffers',None,[I,C.POINTER(U)]),
   ('glBindFramebuffer',None,[U,U]),('glFramebufferTexture2D',None,[U,U,U,U,I]),('glCheckFramebufferStatus',U,[U]),
   ('glDrawBuffers',None,[I,C.POINTER(U)]),('glReadBuffer',None,[U]),('glViewport',None,[I,I,I,I]),
   ('glDrawArrays',None,[U,I,I]),('glFinish',None,[]),('glPixelStorei',None,[U,I]),
   ('glReadPixels',None,[I,I,I,I,U,U,V])]:api(gl,name,rt,*args0)
  def eg(name,value):
   e=egl.eglGetError();check(name,bool(value) and e==0x3000,hex(e));return value
  def ge(name):
   e=gl.glGetError();check(name,e==0,hex(e))
  display=eg('display',egl.eglGetDisplay(None));ma,mi=I(),I();eg('initialize',egl.eglInitialize(display,C.byref(ma),C.byref(mi)));eg('GLES API',egl.eglBindAPI(0x30a0))
  attrs=(I*19)(0x3033,1,0x3040,0x40,0x3024,8,0x3023,8,0x3022,8,0x3021,8,0x3031,0,0x3032,0,0x3025,0,0x3038)
  config,count=V(),I();eg('ES3 config',egl.eglChooseConfig(display,attrs,C.byref(config),1,C.byref(count)));check('usable config',count.value==1)
  surface=eg('1x1 pbuffer',egl.eglCreatePbufferSurface(display,config,(I*5)(0x3057,1,0x3056,1,0x3038)))
  context=eg('ES3 context',egl.eglCreateContext(display,config,None,(I*3)(0x3098,3,0x3038)));eg('current',egl.eglMakeCurrent(display,surface,surface,context))
  for key,en in [('vendor',0x1f00),('renderer',0x1f01),('version',0x1f02),('glsl',0x8b8c),('extensions',0x1f03)]:result[key]=(gl.glGetString(en) or b'').decode()
  check('physical A650','Adreno' in result['renderer'] and '650' in result['renderer'],result['renderer'])
  check('float target supported','GL_EXT_color_buffer_float' in result['extensions'])
  for cap in [0x0bd0,0x0be2,0x0b71,0x0b44,0x0c11,0x809e,0x80a0]:gl.glDisable(cap)
  ge('disabled dither/blend/depth/cull/scissor/coverage')
  maxdb=I();gl.glGetIntegerv(0x8824,C.byref(maxdb));check('three draw buffers',maxdb.value>=3,maxdb.value)
  program=gl.glCreateProgram()
  for label,kind,s in [('vs',0x8b31,VS),('fs',0x8b30,FS)]:
   sh=gl.glCreateShader(kind);txt=C.c_char_p(s);gl.glShaderSource(sh,1,C.byref(txt),None);gl.glCompileShader(sh);ok=I();log=C.create_string_buffer(4096);gl.glGetShaderiv(sh,0x8b81,C.byref(ok));gl.glGetShaderInfoLog(sh,len(log),None,log);check(label+' compile',ok.value==1,log.value.decode());gl.glAttachShader(program,sh)
  gl.glProgramParameteri(program,0x8257,1);gl.glLinkProgram(program);ok=I();log=C.create_string_buffer(4096);gl.glGetProgramiv(program,0x8b82,C.byref(ok));gl.glGetProgramInfoLog(program,len(log),None,log);check('link',ok.value==1,log.value.decode());gl.glUseProgram(program)
  loc=gl.glGetUniformLocation(program,b'color');check('uniform active',loc>=0,loc)
  fb=U();gl.glGenFramebuffers(1,C.byref(fb));gl.glBindFramebuffer(0x8d40,fb)
  width=len(CASES);textures=(U*3)();gl.glGenTextures(3,textures)
  formats=[('rgba8',0x8058,0x1908,0x1401,1),('rgba32f',0x8814,0x1908,0x1406,4),('rgba32ui',0x8d70,0x8d99,0x1405,4)]
  for n,(_,internal,fmt,typ,size) in enumerate(formats):
   gl.glBindTexture(0x0de1,textures[n])
   for par,v in [(0x2801,0x2600),(0x2800,0x2600),(0x2802,0x812f),(0x2803,0x812f)]:gl.glTexParameteri(0x0de1,par,v)
   data=(C.c_ubyte*(width*4*size))(*([0xa5]*(width*4*size)));gl.glTexImage2D(0x0de1,0,internal,width,1,0,fmt,typ,data);gl.glFramebufferTexture2D(0x8d40,0x8ce0+n,0x0de1,textures[n],0)
  gl.glDrawBuffers(3,(U*3)(0x8ce0,0x8ce1,0x8ce2));status=gl.glCheckFramebufferStatus(0x8d40);check('mixed MRT FBO complete',status==0x8cd5,hex(status));ge('draw setup')
  for n,(name,words) in enumerate(CASES):
   values=struct.unpack('<4f',struct.pack('<4I',*words));gl.glUniform4f(loc,*values);gl.glViewport(n,0,1,1);gl.glDrawArrays(4,0,3)
  gl.glFinish();ge('bounded boundary draws complete');gl.glPixelStorei(0x0d05,1)
  raw={}
  for n,(name,internal,fmt,typ,size) in enumerate(formats):
   gl.glReadBuffer(0x8ce0+n);pixels=(C.c_ubyte*(width*4*size))();gl.glReadPixels(0,0,width,1,fmt,typ,pixels);ge(name+' readback');raw[name]=bytes(pixels);(out/(name+'.bin')).write_bytes(raw[name])
  cases=[]
  for n,(name,words) in enumerate(CASES):
   fbits=list(struct.unpack_from('<4I',raw['rgba32f'],n*16));ubits=list(struct.unpack_from('<4I',raw['rgba32ui'],n*16));cases.append({'id':name,'input_words':[f'{w:08x}' for w in words],'rgba8':list(raw['rgba8'][n*4:n*4+4]),'float_output_words':[f'{w:08x}' for w in fbits],'bit_output_words':[f'{w:08x}' for w in ubits],'float_exact':fbits==words,'bits_exact':ubits==words})
  result['cases']=cases;check('all exact highp/bit outputs',all(x['float_exact'] and x['bits_exact'] for x in cases))
  length=I();gl.glGetProgramiv(program,0x8741,C.byref(length));check('bounded retrievable binary',0<length.value<=16*1024**2,length.value)
  data=(C.c_ubyte*length.value)();actual=I();format_=U();gl.glGetProgramBinary(program,length.value,C.byref(actual),C.byref(format_),data);ge('program binary retrieval');binary=bytes(data[:actual.value]);(out/'program.bin').write_bytes(binary);result['program_binary']={'bytes':len(binary),'format':hex(format_.value),'sha256':digest(binary)}
  result['attachments']={k:{'bytes':len(v),'sha256':digest(v),'hex':v.hex()} for k,v in raw.items()};result['success']=True
 except Exception:result['error']=traceback.format_exc()
 finally:
  if egl and display:
   if context:egl.eglMakeCurrent(display,None,None,None);egl.eglDestroyContext(display,context)
   if surface:egl.eglDestroySurface(display,surface)
   egl.eglTerminate(display)
  result['elapsed_seconds']=round(time.monotonic()-started,6);(out/'result.json').write_text(json.dumps(result,indent=2)+'\n')
  print(json.dumps({k:v for k,v in result.items() if k not in ['checks','extensions','vs','fs','cases','attachments','boundary_scalars']},indent=2))
 return 0 if result['success'] else 1
if __name__=='__main__':raise SystemExit(main())
