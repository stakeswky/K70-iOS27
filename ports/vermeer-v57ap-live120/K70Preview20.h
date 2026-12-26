// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once
#include <stdint.h>
#include <stddef.h>
// A narrow impulsive line in landscape sensor coordinates appears vertical on
// the handset. Correct only coherent outliers. No blending across time, scene
// edges, the padding at the end of a row, or full resolution still images.
static inline int k70_line_error20(int a,int b,int c) {
    int d=a-c;
    return d < -14 || d > 14 ? 0 : b-((a+c+1)>>1);
}
static inline unsigned k70_repair_rows20(uint8_t *plane,size_t pitch,unsigned w,unsigned h) {
    if (!plane || w<24 || pitch<w || h<3) return 0;
    unsigned fixed=0;
    for (unsigned i=1;i+1<h;i++) {
        uint8_t *b=plane+(size_t)i*pitch;
        const uint8_t *a=b-pitch, *c=b+pitch;
        for (unsigned x=0;x+24<=w;x+=24) {
            unsigned pos=0,neg=0;
            for (unsigned j=x;j<x+24;j+=3) {
                int e=k70_line_error20(a[j],b[j],c[j]);
                pos+=e>22; neg+=e< -22;
            }
            if (pos<6 && neg<6) continue;
            for (unsigned j=x;j<x+24;j++) {
                int e=k70_line_error20(a[j],b[j],c[j]);
                if (pos>=6 ? e>16 : e< -16) { b[j]=(uint8_t)(b[j]-e); ++fixed; }
            }
        }
    }
    return fixed;
}
