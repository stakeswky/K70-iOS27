// SPDX-License-Identifier: GPL-3.0-or-later
// One pass over destination pairs. Use the same gyro-independent lens grid,
// Bayer order and tone tables as the full path without a 1640x1232 scratch frame.
#pragma once
static inline unsigned k70_grid21(int32_t value, unsigned n) {
    unsigned z=value<=0 ? 0u : ((unsigned)value>>16);
    return z<n ? z : n-1;
}
static inline int32_t k70_lerp21(int32_t a,int32_t b,int64_t t) {
    return a+(int32_t)((((int64_t)b-a)*t)>>16);
}
// Cache source offsets only. Never cache a pixel or reuse an image.
static K70_DM_LOCK_T k70_map_lock21=K70_DM_LOCK_INIT;
static uint32_t *k70_offsets21;
static size_t k70_map_len21;
static uint32_t k70_stride21;
static K70WarpGridCacheV6 k70_last_grid21;
static inline void k70_release_map21(void) {
    K70_DM_LOCK(&k70_map_lock21);
    free(k70_offsets21);k70_offsets21=NULL;k70_map_len21=0;k70_stride21=0;
    K70_DM_UNLOCK(&k70_map_lock21);
}
static inline void k70_map_strip21(const K70RawFrameDesc *s,const K70WarpGridCacheV6 *g,
                                   uint32_t *map,unsigned start,unsigned end) {
    unsigned h=g->dstH;
    unsigned gy=0;
    for (unsigned y=start;y<end && y<h;y++) {
        while (gy+1<K70_WARP_GY && g->cellY[gy+1]<=y) ++gy;
        unsigned y0=g->cellY[gy], y1=g->cellY[gy+1];
        int64_t wy=((int64_t)(y-y0)<<16)/(y1>y0?y1-y0:1);
        uint32_t *p=map+y*g->dstW;
        for (unsigned i=0;i<K70_WARP_GX;i++) {
            unsigned x0=g->cellX[i],x1=g->cellX[i+1];
            if (x1<=x0) continue;
            int32_t u=k70_lerp21(g->gxX[gy][i],g->gxX[gy+1][i],wy);
            int32_t v=k70_lerp21(g->gxY[gy][i],g->gxY[gy+1][i],wy);
            int32_t du=(k70_lerp21(g->gxX[gy][i+1],g->gxX[gy+1][i+1],wy)-u)/(int32_t)(x1-x0);
            int32_t dv=(k70_lerp21(g->gxY[gy][i+1],g->gxY[gy+1][i+1],wy)-v)/(int32_t)(x1-x0);
            for(unsigned x=x0;x<x1;x++,u+=du,v+=dv) {
                unsigned sx=k70_grid21(u,s->width/2),sy=k70_grid21(v,s->height/2);
                p[x]=sy*2u*s->stride+(sx>>1)*5u+(sx&1u)*2u;
            }
        }
    }
}
// The video planes are SDR8. For these only, use the high bytes of each
// RAW10 group at bin centers. Full-resolution stills keep all 10 input bits.
static inline void k70_project_strip21(const K70RawFrameDesc *s,const K70ToneGains *t,
                                       const uint32_t *map,uint8_t *yy,size_t ys,
                                       uint8_t *uv,size_t us,unsigned w,unsigned h,bool full,
                                       unsigned start,unsigned end) {
    unsigned rx=s->bayerOrder&1,ry=(s->bayerOrder&2) ? s->stride : 0;
    unsigned bx=rx^1,by=s->stride-ry;
    const uint8_t *red=s->data+ry+rx,*blue=s->data+by+bx;
    const uint8_t *g0=s->data+ry+bx,*g1=s->data+by+rx;
    for (unsigned y=start;y<end && y<h;y++) {
        const uint32_t *offsets=map+y*w;
        uint8_t *row=yy+y*ys,*chroma=uv+(y/2)*us;
        for(unsigned x=0;x<w;x+=2){
            uint32_t a=offsets[x],b=offsets[x+1];
            k70_rgb_pair_to_yuv_scalar(t->lutR[4*red[a]+2],t->lutG[2*(g0[a]+g1[a])+2],t->lutB[4*blue[a]+2],
                                       t->lutR[4*red[b]+2],t->lutG[2*(g0[b]+g1[b])+2],t->lutB[4*blue[b]+2],
                                       full,!(y&1),row+x,chroma+x);
        }
    }
}
static inline bool k70_preview21(const K70RawFrameDesc *s,uint8_t *y,size_t ys,
                                uint8_t *uv,size_t us,uint32_t w,uint32_t h,bool full) {
    int64_t a=k70_now_us();
    K70ToneGains gains; k70_estimate_gains(s,&gains);
    K70WarpGridCacheV6 grid;
    k70_get_warp_grid_v7(s->width/2,s->height/2,w,h,s->quarterTurns,s->mirrorX,
                        s->zoomFactor,s->ldcK1,s->ldcK2,&grid);
    K70_DM_LOCK(&k70_map_lock21);
    size_t bytes=(size_t)w*h*sizeof(uint32_t);
    if(bytes>k70_map_len21) {
        uint32_t *buf=(uint32_t *)realloc(k70_offsets21,bytes);
        if(!buf) {K70_DM_UNLOCK(&k70_map_lock21);return false;}
        k70_offsets21=buf;k70_map_len21=bytes;k70_stride21=0;
    }
    bool refresh=k70_stride21!=s->stride || memcmp(&grid,&k70_last_grid21,sizeof(grid))!=0;
    uint32_t *map=k70_offsets21;
    int64_t b=k70_now_us();
#if K70_DEMOSAIC_HAS_GCD
    const K70ToneGains *t=&gains;
    const K70WarpGridCacheV6 *g=&grid;
    __block uint32_t cursor=0;
    dispatch_apply(K70_WORK_BIG_WORKERS,dispatch_get_global_queue(QOS_CLASS_USER_INTERACTIVE,0),^(size_t idx) {
        (void)idx;
        for (;;) {
            unsigned start=__atomic_fetch_add(&cursor,16u,__ATOMIC_RELAXED);
            if(start>=h) break;
            if(refresh) k70_map_strip21(s,g,map,start,start+16);
            k70_project_strip21(s,t,map,y,ys,uv,us,w,h,full,start,start+16);
        }
    });
#else
    if(refresh) k70_map_strip21(s,&grid,map,0,h);
    k70_project_strip21(s,&gains,map,y,ys,uv,us,w,h,full,0,h);
#endif
    if(refresh) {k70_last_grid21=grid;k70_stride21=s->stride;}
    K70_DM_UNLOCK(&k70_map_lock21);
    gK70LastDemosaicTiming.gainsUs=b-a;
    gK70LastDemosaicTiming.stage1Us=k70_now_us()-b;
    gK70LastDemosaicTiming.stage2Us=0;
    gK70LastDemosaicTiming.usedQuadPreview=1;
    return true;
}
