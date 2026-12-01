/* SPDX-License-Identifier: GPL-2.0-or-later
 * Native Android shell counterpart of the pinned joint VS/FS probe.
 * Uses public EGL/GLES only, an 8x8 pbuffer, no root, no global setting writes.
 */
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <sys/stat.h>
#include <unistd.h>
#include <EGL/egl.h>
#include <GLES3/gl3.h>
#include "cases_data.h"

static const char *output_dir;
static FILE *report;
static int failures, draws;
static EGLDisplay display=EGL_NO_DISPLAY;
static EGLSurface surface=EGL_NO_SURFACE;
static EGLContext context=EGL_NO_CONTEXT;
static GLuint vao, buffers[2], feedback, framebuffer, textures[3];
static const GLenum attachment_formats[3]={GL_RGBA,GL_RGBA,GL_RGBA_INTEGER};
static const GLenum attachment_types[3]={GL_UNSIGNED_BYTE,GL_FLOAT,GL_UNSIGNED_INT};
static const GLint internal_formats[3]={GL_RGBA8,GL_RGBA32F,GL_RGBA32UI};
static const size_t attachment_sizes[3]={256,1024,1024};
static const char *attachment_names[3]={"rgba8","rgba32f","rgba32ui"};
static const char *uniform_names[7]={"u_scale","u_offset","u_vertex_gain","u_vertex_bias","u_fragment_gain","u_fragment_bias","u_threshold"};
static const char *tf_names[3]={"capture_position","v_color","v_gate"};

static void check(int condition,const char *name)
{
    if (!condition) { failures++; printf("FAIL %s\n",name); }
    else printf("PASS %s\n",name);
}
static int gl_ok(const char *name)
{
    GLenum error=glGetError();
    if (error) { printf("GL_ERROR %s 0x%x\n",name,error); failures++; }
    return error==GL_NO_ERROR;
}
static int egl_ok(int condition,const char *name)
{
    EGLint error=eglGetError();
    if (!condition || error!=EGL_SUCCESS) {
        printf("EGL_ERROR %s 0x%x\n",name,error); failures++; return 0;
    }
    return 1;
}
static int save_file(const char *name,const void *data,size_t size)
{
    char path[768];
    if(snprintf(path,sizeof path,"%s/%s",output_dir,name)>=(int)sizeof path) return 0;
    FILE *f=fopen(path,"wb");
    if(!f) { failures++; printf("FILE_ERROR %s\n",name); return 0; }
    int good=fwrite(data,1,size,f)==size;
    good=(fclose(f)==0)&&good;
    if(!good) {failures++;printf("FILE_ERROR %s\n",name);}
    return good;
}
static void save_string(const char *name,const char *value)
{
    if(value) save_file(name,value,strlen(value));
}
static int setup(void)
{
    display=eglGetDisplay(EGL_DEFAULT_DISPLAY);
    if(!egl_ok(display!=EGL_NO_DISPLAY,"get display"))return 0;
    EGLint major=0,minor=0;
    if(!egl_ok(eglInitialize(display,&major,&minor),"initialize"))return 0;
    if(!egl_ok(eglBindAPI(EGL_OPENGL_ES_API),"bind API"))return 0;
    EGLint attrs[]={EGL_SURFACE_TYPE,EGL_PBUFFER_BIT,EGL_RENDERABLE_TYPE,0x40,
        EGL_RED_SIZE,8,EGL_GREEN_SIZE,8,EGL_BLUE_SIZE,8,EGL_ALPHA_SIZE,8,
        EGL_SAMPLES,0,EGL_SAMPLE_BUFFERS,0,EGL_DEPTH_SIZE,0,EGL_NONE};
    EGLConfig config;EGLint count=0;
    if(!egl_ok(eglChooseConfig(display,attrs,&config,1,&count),"choose config") || count!=1)return 0;
    EGLint pbuf[]={EGL_WIDTH,8,EGL_HEIGHT,8,EGL_NONE};
    surface=eglCreatePbufferSurface(display,config,pbuf);
    if(!egl_ok(surface!=EGL_NO_SURFACE,"pbuffer"))return 0;
    EGLint ctx[]={EGL_CONTEXT_CLIENT_VERSION,3,EGL_NONE};
    context=eglCreateContext(display,config,EGL_NO_CONTEXT,ctx);
    if(!egl_ok(context!=EGL_NO_CONTEXT,"context"))return 0;
    if(!egl_ok(eglMakeCurrent(display,surface,surface,context),"make current"))return 0;
    const char *renderer=(const char*)glGetString(GL_RENDERER);
    const char *vendor=(const char*)glGetString(GL_VENDOR);
    const char *version=(const char*)glGetString(GL_VERSION);
    const char *extensions=(const char*)glGetString(GL_EXTENSIONS);
    printf("UID %u\nVENDOR %s\nRENDERER %s\nVERSION %s\n",getuid(),vendor?vendor:"",renderer?renderer:"",version?version:"");
    save_string("renderer.txt",renderer);save_string("vendor.txt",vendor);
    save_string("gl-version.txt",version);save_string("extensions.txt",extensions);
    save_string("reference-source.sha256",reference_source_sha256);
    if(!renderer || !strstr(renderer,"Adreno") || !strstr(renderer,"650")) {
        check(0,"physical A650 renderer");return 0;
    }
    if(!extensions || !strstr(extensions,"GL_EXT_color_buffer_float")) {
        check(0,"float target support");return 0;
    }
    GLenum caps[]={GL_DITHER,GL_BLEND,GL_DEPTH_TEST,GL_CULL_FACE,GL_SCISSOR_TEST,
        GL_SAMPLE_ALPHA_TO_COVERAGE,GL_SAMPLE_COVERAGE,GL_RASTERIZER_DISCARD};
    for(unsigned i=0;i<sizeof caps/sizeof caps[0];i++)glDisable(caps[i]);
    glPixelStorei(GL_PACK_ALIGNMENT,1);glPixelStorei(GL_UNPACK_ALIGNMENT,1);
    GLint draw_buffers=0,tf_components=0,binary_formats=0;
    glGetIntegerv(GL_MAX_DRAW_BUFFERS,&draw_buffers);
    glGetIntegerv(GL_MAX_TRANSFORM_FEEDBACK_INTERLEAVED_COMPONENTS,&tf_components);
    glGetIntegerv(GL_NUM_PROGRAM_BINARY_FORMATS,&binary_formats);
    if(draw_buffers<3 || tf_components<8 || binary_formats<=0) {
        check(0,"MRT TF program binary limits");return 0;
    }
    glGenVertexArrays(1,&vao);glBindVertexArray(vao);
    glGenBuffers(2,buffers);
    glGenTransformFeedbacks(1,&feedback);glBindTransformFeedback(GL_TRANSFORM_FEEDBACK,feedback);
    glGenFramebuffers(1,&framebuffer);glBindFramebuffer(GL_FRAMEBUFFER,framebuffer);
    glGenTextures(3,textures);
    for(int i=0;i<3;i++) {
        glBindTexture(GL_TEXTURE_2D,textures[i]);
        glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_MIN_FILTER,GL_NEAREST);
        glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_MAG_FILTER,GL_NEAREST);
        glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_WRAP_S,GL_CLAMP_TO_EDGE);
        glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_WRAP_T,GL_CLAMP_TO_EDGE);
        glTexImage2D(GL_TEXTURE_2D,0,internal_formats[i],8,8,0,attachment_formats[i],attachment_types[i],NULL);
        glFramebufferTexture2D(GL_FRAMEBUFFER,GL_COLOR_ATTACHMENT0+i,GL_TEXTURE_2D,textures[i],0);
    }
    GLenum attachments[]={GL_COLOR_ATTACHMENT0,GL_COLOR_ATTACHMENT1,GL_COLOR_ATTACHMENT2};
    glDrawBuffers(3,attachments);
    if(glCheckFramebufferStatus(GL_FRAMEBUFFER)!=GL_FRAMEBUFFER_COMPLETE) {
        check(0,"framebuffer complete");return 0;
    }
    return gl_ok("setup");
}
static int link_ok(GLuint p,const char *tag)
{
    GLint linked=0;char info[8192]={0};
    glGetProgramiv(p,GL_LINK_STATUS,&linked);
    glGetProgramInfoLog(p,sizeof info,NULL,info);
    if(info[0])printf("LINK_LOG %s %s\n",tag,info);
    if(!linked){check(0,tag);return 0;}
    return gl_ok(tag);
}
static GLuint compile_program(void)
{
    GLuint p=glCreateProgram();
    GLenum kinds[]={GL_VERTEX_SHADER,GL_FRAGMENT_SHADER};
    const char *sources[]={vertex_source,fragment_source};
    for(int i=0;i<2;i++) {
        GLuint shader=glCreateShader(kinds[i]);GLint good=0;char info[8192]={0};
        glShaderSource(shader,1,&sources[i],NULL);glCompileShader(shader);
        glGetShaderiv(shader,GL_COMPILE_STATUS,&good);
        glGetShaderInfoLog(shader,sizeof info,NULL,info);
        if(info[0])printf("SHADER_LOG %d %s\n",i,info);
        if(!good || !gl_ok("compile shader")) {
            check(0,"shader compile");glDeleteShader(shader);glDeleteProgram(p);return 0;
        }
        glAttachShader(p,shader);glDeleteShader(shader);
    }
    glProgramParameteri(p,GL_PROGRAM_BINARY_RETRIEVABLE_HINT,GL_TRUE);
    glTransformFeedbackVaryings(p,3,tf_names,GL_INTERLEAVED_ATTRIBS);
    glLinkProgram(p);
    if(!link_ok(p,"source link")) {glDeleteProgram(p);return 0;}
    return p;
}
static int bindings(GLuint p,GLint *locations)
{
    const char *attributes[]={"a_position","a_color","a_gate","a_w"};
    const char *outputs[]={"rgba8_color","float_color","bit_color"};
    for(int i=0;i<7;i++) {
        locations[i]=glGetUniformLocation(p,uniform_names[i]);
        if(locations[i]<0) {check(0,uniform_names[i]);return 0;}
    }
    for(int i=0;i<4;i++)if(glGetAttribLocation(p,attributes[i])!=i){check(0,"attribute binding");return 0;}
    for(int i=0;i<3;i++)if(glGetFragDataLocation(p,outputs[i])!=i){check(0,"MRT binding");return 0;}
    GLint count=0,mode=0;
    glGetProgramiv(p,GL_TRANSFORM_FEEDBACK_VARYINGS,&count);
    glGetProgramiv(p,GL_TRANSFORM_FEEDBACK_BUFFER_MODE,&mode);
    if(count!=3 || mode!=GL_INTERLEAVED_ATTRIBS){check(0,"transform feedback layout");return 0;}
    GLenum types[]={GL_FLOAT_VEC4,GL_FLOAT_VEC3,GL_FLOAT};
    for(int i=0;i<3;i++) {
        char name[256]={0};GLsizei length;GLint size;GLenum type;
        glGetTransformFeedbackVarying(p,i,sizeof name,&length,&size,&type,name);
        if(strcmp(name,tf_names[i]) || size!=1 || type!=types[i]) {
            check(0,"transform feedback varying");return 0;
        }
    }
    return gl_ok("bindings");
}
struct capture { unsigned char tf[96],rgba8[256],rgba32f[1024],rgba32ui[1024]; };
static struct capture first[6];
static int render(GLuint program,GLint *u,const struct probe_case *c,const char *phase,struct capture *capture)
{
    char tag[256],name[256];
    snprintf(tag,sizeof tag,"%s/%s",phase,c->name);
    glUseProgram(program);
    glUniform2f(u[0],c->scale[0],c->scale[1]);glUniform2f(u[1],c->offset[0],c->offset[1]);
    glUniform3f(u[2],c->vertex_gain[0],c->vertex_gain[1],c->vertex_gain[2]);
    glUniform3f(u[3],c->vertex_bias[0],c->vertex_bias[1],c->vertex_bias[2]);
    glUniform3f(u[4],c->fragment_gain[0],c->fragment_gain[1],c->fragment_gain[2]);
    glUniform1f(u[5],c->fragment_bias);glUniform1f(u[6],c->threshold);
    glBindVertexArray(vao);glBindBuffer(GL_ARRAY_BUFFER,buffers[0]);
    glBufferData(GL_ARRAY_BUFFER,sizeof c->vertices,c->vertices,GL_STATIC_DRAW);
    const GLint sizes[]={2,3,1,1};const uintptr_t offsets[]={0,8,20,24};
    for(int i=0;i<4;i++) {
        glVertexAttribPointer(i,sizes[i],GL_FLOAT,GL_FALSE,28,(const void*)offsets[i]);
        glEnableVertexAttribArray(i);
    }
    unsigned char sentinel[1024];memset(sentinel,0xa5,sizeof sentinel);
    glBindTransformFeedback(GL_TRANSFORM_FEEDBACK,feedback);
    glBindBuffer(GL_TRANSFORM_FEEDBACK_BUFFER,buffers[1]);
    glBufferData(GL_TRANSFORM_FEEDBACK_BUFFER,96,sentinel,GL_STREAM_READ);
    glBindBufferBase(GL_TRANSFORM_FEEDBACK_BUFFER,0,buffers[1]);
    glBindFramebuffer(GL_FRAMEBUFFER,framebuffer);
    for(int i=0;i<3;i++) {
        glBindTexture(GL_TEXTURE_2D,textures[i]);
        glTexImage2D(GL_TEXTURE_2D,0,internal_formats[i],8,8,0,attachment_formats[i],attachment_types[i],sentinel);
    }
    glViewport(0,0,8,8);
    if(!gl_ok("pre draw"))return 0;
    glBeginTransformFeedback(GL_TRIANGLES);glDrawArrays(GL_TRIANGLES,0,3);glEndTransformFeedback();glFinish();
    if(!gl_ok("draw"))return 0;
    draws++;
    glBindBuffer(GL_TRANSFORM_FEEDBACK_BUFFER,buffers[1]);
    void *mapped=glMapBufferRange(GL_TRANSFORM_FEEDBACK_BUFFER,0,96,GL_MAP_READ_BIT);
    if(!mapped || !gl_ok("map transform feedback"))return 0;
    memcpy(capture->tf,mapped,96);
    if(glUnmapBuffer(GL_TRANSFORM_FEEDBACK_BUFFER)!=GL_TRUE || !gl_ok("unmap transform feedback"))return 0;
    unsigned char *raw[]={capture->rgba8,capture->rgba32f,capture->rgba32ui};
    for(int i=0;i<3;i++) {
        glReadBuffer(GL_COLOR_ATTACHMENT0+i);
        glReadPixels(0,0,8,8,attachment_formats[i],attachment_types[i],raw[i]);
        if(!gl_ok("read pixels"))return 0;
        snprintf(name,sizeof name,"%s-%s-%s.bin",phase,c->name,attachment_names[i]);
        save_file(name,raw[i],attachment_sizes[i]);
    }
    snprintf(name,sizeof name,"%s-%s-vertices.bin",phase,c->name);save_file(name,c->vertices,sizeof c->vertices);
    snprintf(name,sizeof name,"%s-%s-transform-feedback.bin",phase,c->name);save_file(name,capture->tf,96);
    int tf_ok=memcmp(capture->tf,c->tf,96)==0;
    int rgba_ok=memcmp(capture->rgba8,c->rgba8,256)==0;
    int float_ok=1,bits_ok=1,coverage_ok=1;double max_error=0;int covered=0;
    const int float_swizzle[]={3,2,1,0},uint_swizzle[]={1,0,3,2};
    for(int n=0;n<64;n++) {
        uint32_t a[4],b[4],ca[4],cb[4];
        memcpy(a,capture->rgba32f+n*16,16);memcpy(b,capture->rgba32ui+n*16,16);
        for(int k=0;k<4;k++) {ca[float_swizzle[k]]=a[k];cb[uint_swizzle[k]]=b[k];}
        if(memcmp(ca,cb,16))bits_ok=0;
        if(!c->coverage[n]) {
            if(memcmp(capture->rgba32f+n*16,sentinel,16) || memcmp(capture->rgba32ui+n*16,sentinel,16))coverage_ok=0;
            continue;
        }
        covered++;
        float actual[4],expected[4];
        memcpy(actual,capture->rgba32f+n*16,16);memcpy(expected,c->rgba32f+n*16,16);
        for(int k=0;k<4;k++) {
            double error=fabs((double)actual[k]-expected[k]);
            if(!isfinite(actual[k]) || error>0x1p-20)float_ok=0;
            if(error>max_error)max_error=error;
        }
    }
    float_ok=float_ok&&coverage_ok;
    int good=tf_ok&&rgba_ok&&float_ok&&bits_ok;
    printf("CASE %s tf=%d rgba8=%d float=%d bits=%d coverage=%d max_error=%.9g\n",tag,tf_ok,rgba_ok,float_ok,bits_ok,covered,max_error);
    if(!good)failures++;
    fprintf(report,"%s{\"phase\":\"%s\",\"case\":\"%s\",\"tf_exact\":%s,\"rgba8_exact\":%s,\"float_reference\":%s,\"mrt_bit_identity\":%s,\"background_untouched\":%s,\"covered_pixels\":%d,\"max_float_error\":%.9g}",
      draws>1?",\n":"",phase,c->name,tf_ok?"true":"false",rgba_ok?"true":"false",float_ok?"true":"false",bits_ok?"true":"false",coverage_ok?"true":"false",covered,max_error);
    fflush(report);
    return 1;
}
static void *program_binary(GLuint program,const char *file,GLsizei *returned,GLenum *format)
{
    GLint length=0;glGetProgramiv(program,GL_PROGRAM_BINARY_LENGTH,&length);
    if(length<=0 || length>16*1024*1024) {check(0,"program binary length");return NULL;}
    void *data=malloc((size_t)length);
    if(!data){check(0,"program binary allocate");return NULL;}
    glGetProgramBinary(program,length,returned,format,data);
    if(!gl_ok("program binary retrieval") || *returned<=0 || *returned>length) {
        check(0,"program binary returned length");free(data);return NULL;
    }
    save_file(file,data,(size_t)*returned);return data;
}
int main(int argc,char **argv,char **env)
{
    (void)env;
    if(argc!=2) {printf("usage: %s NEW_OUTPUT_DIRECTORY\n",argv[0]);return 2;}
    output_dir=argv[1];
    if(mkdir(output_dir,0700)!=0){printf("Output directory must be new and writable\n");return 2;}
    char path[768];
    snprintf(path,sizeof path,"%s/result.json",output_dir);
    report=fopen(path,"wb");if(!report)return 2;
    fprintf(report,"{\"schema\":\"a650-native-shell-joint-vsfs-v1\",\"reference_source_sha256\":\"%s\",\"uid\":%u,\"scope\":\"Bounded real vendor GLES VS and FS execution, varying interpolation and binary reload. Does not establish QEMU implementation, all shaders or complete OS graphics.\",\"cases\":[\n",reference_source_sha256,getuid());
    save_string("vertex.glsl",vertex_source);save_string("fragment.glsl",fragment_source);
    int complete=0;GLuint original=0,restored=0;void *binary=NULL,*reload_binary=NULL;
    GLsizei length=0,reload_length=0;GLenum format=0,reload_format=0;GLint uniforms[7];
    if(!setup())goto done;
    original=compile_program();if(!original || !bindings(original,uniforms))goto done;
    for(int i=0;i<6;i++)if(!render(original,uniforms,&cases[i],"source",&first[i]))goto done;
    binary=program_binary(original,"program.bin",&length,&format);if(!binary)goto done;
    glUseProgram(0);glDeleteProgram(original);original=0;
    restored=glCreateProgram();glProgramParameteri(restored,GL_PROGRAM_BINARY_RETRIEVABLE_HINT,GL_TRUE);
    glProgramBinary(restored,format,binary,length);
    if(!link_ok(restored,"binary reload") || !bindings(restored,uniforms))goto done;
    for(int i=0;i<6;i++) {
        struct capture actual;
        memset(&actual,0,sizeof actual);
        if(!render(restored,uniforms,&cases[i],"binary",&actual))goto done;
        check(memcmp(&actual,&first[i],sizeof actual)==0,"source and binary reload byte identity");
    }
    reload_binary=program_binary(restored,"reloaded-program.bin",&reload_length,&reload_format);
    if(!reload_binary)goto done;
    printf("BINARY format=0x%x bytes=%d reloaded_format=0x%x bytes=%d same_bytes=%d\n",
      format,length,reload_format,reload_length,
      length==reload_length&&format==reload_format&&memcmp(binary,reload_binary,(size_t)length)==0);
    complete=1;
done:
    if(context!=EGL_NO_CONTEXT) {
        glUseProgram(0);
        if(original)glDeleteProgram(original);
        if(restored)glDeleteProgram(restored);
        eglMakeCurrent(display,EGL_NO_SURFACE,EGL_NO_SURFACE,EGL_NO_CONTEXT);
        eglDestroyContext(display,context);
    }
    if(surface!=EGL_NO_SURFACE)eglDestroySurface(display,surface);
    if(display!=EGL_NO_DISPLAY)eglTerminate(display);
    free(binary);free(reload_binary);
    int success=complete&&draws==12&&failures==0;
    fprintf(report,"\n],\"completed\":%s,\"physical_execution\":%s,\"draw_calls_completed\":%d,\"failures\":%d,\"program_binary_format\":%u,\"program_binary_bytes\":%d,\"success\":%s}\n",complete?"true":"false",draws>0?"true":"false",draws,failures,format,length,success?"true":"false");
    fclose(report);
    printf("RESULT success=%d completed=%d physical_draws=%d failures=%d\n",success,complete,draws,failures);
    return success?0:1;
}
