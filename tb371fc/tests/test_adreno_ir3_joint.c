/* SPDX-License-Identifier: MIT */
/*
 * Replay unmodified captured A650 VS/FS code. Geometry and interpolation inputs
 * come from executed VS outputs, not captured expected pixels. Hardware readback
 * arrays are consulted only for assertions. This tests the native scalar core;
 * it does not pretend the full VFD/VPC/RB MMIO setup has been captured/replayed.
 */
#include "hw/display/qcom-adreno-ir3.h"
#include "fixtures/adreno-a650-joint-capture.h"
#include <float.h>
#include <inttypes.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(c) do { if (!(c)) { \
    fprintf(stderr, "%s:%d: %s\n",__func__,__LINE__,#c); exit(1); \
} } while(0)
#define BARY3 UINT64_C(0x47300a0200002004)
#define BARY3_HALF (BARY3 | (UINT64_C(1) << 46))
#define BARY_EI UINT64_C(0x4730800000002007)
static uint32_t bits(float v) { uint32_t b;memcpy(&b,&v,4);return b; }
static float fp(uint32_t b) { float v;memcpy(&v,&b,4);return v; }
static uint32_t load32(const unsigned char *p) { return p[0]|((uint32_t)p[1]<<8)|((uint32_t)p[2]<<16)|((uint32_t)p[3]<<24); }
static void constant(uint32_t *words,uint8_t *valid,unsigned n,float f) { words[n]=bits(f);valid[n]=1; }
static double edge(const double a[2],const double b[2],double x,double y)
{ return (b[0]-a[0])*(y-a[1])-(b[1]-a[1])*(x-a[0]); }
static int inside(const double xy[3][2],double area,double x,double y)
{
    for(unsigned k=0;k<3;k++) {
        const double *a=xy[k],*b=xy[(k+1)%3];
        if(area<0) {const double *tmp=a;a=b;b=tmp;}
        double e=edge(a,b,x,y),dx=b[0]-a[0],dy=b[1]-a[1];
        if(e<0 || (e==0 && !(dy<0 || (dy==0 && dx>0))))return 0;
    }
    return 1;
}
static unsigned char unorm(float f)
{
    CHECK(isfinite(f));
    return f<=0?0:f>=1?255:(unsigned char)floor((double)f/0x1.0101p-8+0.5);
}
static unsigned vertices_run,fragments_run,float_word_differences;
static double maximum_error;
static void replay(const JointCase *c,int merged)
{
    AdrenoIR3Varying varying[8]={0};
    uint8_t valid_varying[8]={0,0,0,0,1,1,1,1};
    double xy[3][2],clip_w[3];
    uint32_t vc[20]={0},fc[20]={0};uint8_t vv[20]={0},fv[20]={0};
    for(int i=0;i<2;i++){constant(vc,vv,i,c->scale[i]);constant(vc,vv,4+i,c->offset[i]);}
    for(int i=0;i<3;i++){
        constant(vc,vv,8+i,c->vgain[i]);constant(vc,vv,12+i,c->vbias[i]);
        constant(fc,fv,i,c->fgain[i]);
    }
    constant(vc,vv,16,0);
    constant(fc,fv,4,c->fbias);constant(fc,fv,8,c->threshold);
    constant(fc,fv,16,.5f);constant(fc,fv,17,.125f);constant(fc,fv,18,.25f);
    for(int vertex=0;vertex<3;vertex++) {
        AdrenoIR3State s;adreno_ir3_init(&s,vc,20,merged);s.constant_valid=vv;
        CHECK(adreno_ir3_configure_registers(&s,4,0));
        const float *in=c->vertices+vertex*7;
        for(int k=0;k<5;k++)CHECK(adreno_ir3_reg_write(&s,k,false,bits(in[k])));
        CHECK(adreno_ir3_reg_write(&s,5,false,bits(in[6])));
        CHECK(adreno_ir3_reg_write(&s,6,false,bits(in[5])));
        AdrenoIR3Status status=adreno_ir3_run(&s,captured_vs,sizeof captured_vs,64);
        if(status!=ADRENO_IR3_END)fprintf(stderr,"VS %s status=%s pc=%"PRIu64"\n",c->name,adreno_ir3_status_name(status),s.pc);
        CHECK(status==ADRENO_IR3_END);CHECK(s.executed==11&&s.pc==10);
        /* capture_position is r2.w-r3.z; color/gate is r1.w-r2.z. */
        for(int k=0;k<8;k++) {
            unsigned reg=k<4?11+k:7+k-4;
            CHECK(s.r[reg]==load32(c->tf+vertex*32+k*4));
        }
        for(int k=0;k<4;k++)varying[4+k].vertex[vertex]=s.r[7+k];
        clip_w[vertex]=fp(s.r[3]);CHECK(isfinite(clip_w[vertex])&&clip_w[vertex]>0);
        xy[vertex][0]=(fp(s.r[0])/clip_w[vertex]+1)*4;
        xy[vertex][1]=(fp(s.r[1])/clip_w[vertex]+1)*4;
        vertices_run++;
    }
    double area=edge(xy[0],xy[1],xy[2][0],xy[2][1]);CHECK(area!=0);
    unsigned char rgba[256];memset(rgba,0xa5,sizeof rgba);
    unsigned covered=0,case_differences=0;double case_error=0;
    for(int y=0;y<8;y++)for(int x=0;x<8;x++) {
        double px=x+.5,py=y+.5;
        if(!inside(xy,area,px,py))continue;
        covered++;
        double l[3]={edge(xy[1],xy[2],px,py)/area,edge(xy[2],xy[0],px,py)/area,edge(xy[0],xy[1],px,py)/area};
        double norm=l[0]/clip_w[0]+l[1]/clip_w[1]+l[2]/clip_w[2];
        CHECK(isfinite(norm)&&norm>0);
        /* Perspective correction occurs here, exactly once. */
        float iweight=(float)((l[1]/clip_w[1])/norm);
        float jweight=(float)((l[2]/clip_w[2])/norm);
        AdrenoIR3State s;adreno_ir3_init(&s,fc,20,merged);s.constant_valid=fv;
        CHECK(adreno_ir3_configure_registers(&s,3,0));
        CHECK(adreno_ir3_bind_varyings(&s,varying,valid_varying,8));
        CHECK(adreno_ir3_reg_write(&s,0,false,bits(iweight)));
        CHECK(adreno_ir3_reg_write(&s,1,false,bits(jweight)));
        AdrenoIR3Status status=adreno_ir3_run(&s,captured_fs,sizeof captured_fs,64);
        if(status!=ADRENO_IR3_END)fprintf(stderr,"FS %s %d,%d status=%s pc=%"PRIu64" opcode=%016"PRIx64"\n",c->name,x,y,adreno_ir3_status_name(status),s.pc,s.fault_instruction);
        CHECK(status==ADRENO_IR3_END);CHECK(s.pc==19&&s.executed==20);
        CHECK(s.varying_components_read==4&&s.varying_inputs_released);
        const int float_order[]={3,2,1,0},uint_order[]={1,0,3,2};
        for(int k=0;k<4;k++) {
            uint32_t hw=load32(c->rgba32f+(y*8+x)*16+k*4);
            uint32_t actual=s.r[4+k];
            double error=fabs((double)fp(actual)-fp(hw));
            CHECK(isfinite(fp(actual))&&error<=0x1p-20);
            if(actual!=hw)case_differences++;
            if(error>case_error)case_error=error;
            CHECK(s.r[4+k]==s.r[float_order[k]]);
            CHECK(s.r[8+k]==s.r[uint_order[k]]);
            /* The real driver's float and uint MRTs are independent outputs. */
            CHECK(load32(c->rgba32ui+(y*8+x)*16+k*4)==load32(c->rgba32f+(y*8+x)*16+(3-uint_order[k])*4));
            rgba[(y*8+x)*4+k]=unorm(fp(s.r[k]));
        }
        fragments_run++;
    }
    if(memcmp(rgba,c->rgba8,sizeof rgba)) {
        for(unsigned i=0;i<sizeof rgba;i++)if(rgba[i]!=c->rgba8[i])
            fprintf(stderr,"RGBA8 %s channel=%u actual=%u physical=%u\n",c->name,i,rgba[i],c->rgba8[i]);
    }
    CHECK(memcmp(rgba,c->rgba8,sizeof rgba)==0);
    float_word_differences+=case_differences;
    if(case_error>maximum_error)maximum_error=case_error;
    printf("{\"case\":\"%s\",\"merged\":%d,\"covered_pixels\":%u,\"rgba8_exact\":true,\"float_word_differences\":%u,\"max_float_error\":%.9g}\n",c->name,merged,covered,case_differences,case_error);
}

/* Mesa ir3-cat2.xml defines DST_CONV on a full BARY.F as a half result. */
static void half_destinations(void)
{
    AdrenoIR3Varying varying[8] = {0};
    const uint8_t valid[8] = {1, 1, 1, 1, 1, 1, 1, 1};
    const uint64_t end_inputs = BARY3_HALF | (UINT64_C(1) << 47);
    AdrenoIR3State s;

    for (unsigned merged = 0; merged < 2; merged++) {
        for (unsigned i = 4; i <= 6; i++) {
            for (unsigned j = 0; j < 3; j++) {
                varying[i].vertex[j] = bits(i + j);
            }
        }
        adreno_ir3_init(&s, NULL, 0, merged);
        CHECK(adreno_ir3_bind_varyings(&s, varying, valid, 8));
        s.r[0] = bits(merged ? .25f : 0.0f);
        s.r[1] = bits(merged ? .5f : 0.0f);
        s.r[2] = 0xdeadbeef;
        AdrenoIR3State before = s;

        /*
         * Zero weights yield 4, 5, 6. In merged mode, hr0.zw and hr1.x
         * receive 5.25, 6.25, 7.25 despite the first write aliasing the
         * still-needed J coordinate in r0.y.
         */
        CHECK(adreno_ir3_step(&s, BARY3_HALF, 2) == ADRENO_IR3_RUNNING);
        CHECK(s.pc == 1 && s.executed == 1);
        CHECK(s.varying_components_read == 3 && !s.varying_inputs_released);
        if (merged) {
            CHECK(s.r[1] == 0x46404540 && s.r[2] == 0xdead4740);
            CHECK(!memcmp(s.h, before.h, sizeof(s.h)));
        } else {
            CHECK(s.h[2] == 0x4400 && s.h[3] == 0x4500 && s.h[4] == 0x4600);
            CHECK(!memcmp(s.r, before.r, sizeof(s.r)));
        }

        /*
         * The last value fits F32 but overflows F16. Roll back both
         * preceding writes, the component count and the EI release.
         */
        s = before;
        for (unsigned j = 0; j < 3; j++) {
            varying[6].vertex[j] = bits(65536.0f);
        }
        CHECK(adreno_ir3_step(&s, end_inputs, 2) == ADRENO_IR3_NUMERIC_RANGE);
        CHECK(s.fault_instruction == end_inputs && !s.pc && !s.executed);
        CHECK(!s.varying_components_read && !s.varying_inputs_released);
        CHECK(!memcmp(s.r, before.r, sizeof(s.r)));
        CHECK(!memcmp(s.h, before.h, sizeof(s.h)));
    }
}

static void negatives(void)
{
    AdrenoIR3Varying varying[8]={0};
    for(int k=0;k<8;k++) {varying[k].vertex[0]=bits((float)k);varying[k].vertex[1]=bits((float)k+1);varying[k].vertex[2]=bits((float)k+2);}
    uint8_t valid[8]={1,1,1,1,1,1,1,1};
    AdrenoIR3State s;
    adreno_ir3_init(&s,NULL,0,false);
    s.r[2]=0xdeadbeef;
    CHECK(adreno_ir3_step(&s,BARY3,2)==ADRENO_IR3_BAD_MEMORY);
    CHECK(s.pc==0&&s.executed==0&&s.r[2]==0xdeadbeef);
    adreno_ir3_init(&s,NULL,0,false);
    CHECK(adreno_ir3_bind_varyings(&s,varying,valid,8));
    s.r[0]=bits(.25f);s.r[1]=bits(.5f);
    s.r[2]=s.r[3]=s.r[4]=0xdeadbeef;valid[6]=0;
    CHECK(adreno_ir3_step(&s,BARY3,2)==ADRENO_IR3_BAD_MEMORY);
    CHECK(s.r[2]==0xdeadbeef&&s.r[3]==0xdeadbeef&&s.r[4]==0xdeadbeef&&s.executed==0&&s.varying_components_read==0&&!s.varying_inputs_released);
    valid[6]=1;
    adreno_ir3_init(&s,NULL,0,false);
    CHECK(adreno_ir3_bind_varyings(&s,varying,valid,8));
    s.r[0]=bits(.25f);s.r[1]=bits(.5f);
    CHECK(adreno_ir3_step(&s,BARY3,3)==ADRENO_IR3_RUNNING);
    CHECK(s.r[2]==bits(5.25f)&&s.r[3]==bits(6.25f)&&s.r[4]==bits(7.25f));
    CHECK(s.varying_components_read==3&&!s.varying_inputs_released);
    CHECK(adreno_ir3_step(&s,BARY_EI,3)==ADRENO_IR3_RUNNING);
    CHECK(s.r[0]==bits(8.25f)&&s.r[1]==bits(.5f)&&s.varying_inputs_released&&s.varying_components_read==4);
    CHECK(adreno_ir3_step(&s,BARY3,3)==ADRENO_IR3_BAD_MEMORY);
    CHECK(s.pc==2&&s.executed==2&&s.varying_components_read==4);
    CHECK(!adreno_ir3_bind_varyings(&s,varying,valid,8));
    adreno_ir3_init(&s,NULL,0,false);
    CHECK(adreno_ir3_bind_varyings(&s,varying,valid,8));
    s.r[0]=bits(.25f);s.r[1]=bits(.5f);
    CHECK(adreno_ir3_step(&s,BARY3&~(UINT64_C(1)<<43),2)==ADRENO_IR3_RUNNING);
    CHECK(s.r[2]==bits(5.25f)&&s.r[3]==bits(5.25f)&&s.r[4]==bits(5.25f));
    adreno_ir3_init(&s,NULL,0,false);
    CHECK(adreno_ir3_bind_varyings(&s,varying,valid,8));
    s.r[0]=bits(.25f);s.r[1]=bits(.5f);s.r[2]=0xdeadbeef;
    CHECK(adreno_ir3_step(&s,(BARY3&~UINT64_C(0x3ff))|6,2)==ADRENO_IR3_BAD_MEMORY);
    CHECK(s.r[2]==0xdeadbeef&&s.varying_components_read==0);
    adreno_ir3_init(&s,NULL,0,false);
    CHECK(adreno_ir3_bind_varyings(&s,varying,valid,8));
    s.r[0]=bits(.25f);s.r[1]=bits(.5f);
    CHECK(adreno_ir3_step(&s,BARY3|(UINT64_C(1)<<42),2)==ADRENO_IR3_RUNNING);
    CHECK(s.r[2]==bits(5.25f)); /* SAT is ignored by A6xx BARY.F. */
    const uint64_t unsupported[] = {
        BARY3 & ~(UINT64_C(1) << 52),
        BARY3_HALF & ~(UINT64_C(1) << 52),
        BARY3 | (UINT64_C(1) << 50),
        BARY3 | (UINT64_C(1) << 51),
    };
    for(unsigned i=0;i<sizeof unsupported/sizeof unsupported[0];i++) {
        adreno_ir3_init(&s,NULL,0,false);
        CHECK(adreno_ir3_bind_varyings(&s,varying,valid,8));
        CHECK(adreno_ir3_step(&s,unsupported[i],2)==ADRENO_IR3_UNSUPPORTED);
        CHECK(s.pc==0&&s.executed==0&&s.varying_components_read==0);
    }
    adreno_ir3_init(&s,NULL,0,false);
    CHECK(adreno_ir3_bind_varyings(&s,varying,valid,8));s.r[0]=0x7fc00000;
    CHECK(adreno_ir3_step(&s,BARY3,2)==ADRENO_IR3_NUMERIC_RANGE);
    CHECK(s.executed==0&&s.varying_components_read==0);
    /* All inputs are finite F32, but the third repeated affine result is not.
     * Failure rolls back the successful first two components and their count. */
    adreno_ir3_init(&s,NULL,0,false);
    CHECK(adreno_ir3_bind_varyings(&s,varying,valid,8));
    s.r[0]=bits(FLT_MAX);s.r[1]=bits(0);
    s.r[2]=s.r[3]=s.r[4]=0xdeadbeef;
    varying[6].vertex[0]=bits(-FLT_MAX);varying[6].vertex[1]=bits(FLT_MAX);
    CHECK(adreno_ir3_step(&s,BARY3|(UINT64_C(1)<<47),2)==ADRENO_IR3_NUMERIC_RANGE);
    CHECK(s.pc==0&&s.executed==0&&s.r[2]==0xdeadbeef&&s.r[3]==0xdeadbeef&&s.r[4]==0xdeadbeef);
    CHECK(s.varying_components_read==0&&!s.varying_inputs_released);
}
int main(void)
{
    for(int mode=0;mode<2;mode++)
        for(unsigned i=0;i<sizeof joint_cases/sizeof joint_cases[0];i++)replay(&joint_cases[i],mode);
    half_destinations();
    negatives();
    printf("{\"passed\":true,\"vs_vertices\":%u,\"fs_invocations\":%u,\"physical_float_word_differences\":%u,\"max_float_error\":%.9g,\"scope\":\"captured native VS -> geometric perspective weights -> BARY.F -> native FS; no MMIO raster or Android boot claim\"}\n",vertices_run,fragments_run,float_word_differences,maximum_error);
    return 0;
}
