#include <cassert>
#include <cstdio>
#include <initializer_list>
#include "K70AmbientPolicy.h"
#include "K70BacklightPolicy.h"
int main(){
 for (auto setting:{25u,350u,1200u,2200u,2866u}) {
    K70Ambient::State a;
    K70BacklightPolicy::State slider;
    uint32_t output=0;
    uint64_t t=0;
    auto sample=[&](uint32_t x,int count){
        while(count--){
            t+=50000000;
            auto next=a.update(t,x,true,slider.sliderHoldoffUntilNs);
            if(next) output=next;
        }
        return output;
    };
    sample(102734,80);
    auto pick=slider.evaluate(K70BacklightPolicy::Source::Slider,setting,t);
    a.manual(pick.effectiveGoal);output=pick.effectiveGoal;
    assert(sample(102734,80)==setting);
    for(int i=0;i<100;i++) assert(sample(i%2?99000:106000,1)==setting);
    auto dark=sample(4273,90); assert(dark<=setting && dark>=25);
    assert(sample(102734,100)==setting);
    auto bright=sample(900000,100); assert(bright>=setting && bright<=2866);
    assert(sample(102734,100)==setting);
    a.reset(true);assert(sample(102734,100)==setting);
    a.reset(false);assert(sample(0,90)==setting);
    a.reset(true);assert(sample(102734,90)==setting);
    uint32_t prev=0;
    for(unsigned i=155;i<=2350;++i){auto y=a.adjusted(i);assert(y>=25 && y<=2866 && y>=prev);prev=y;}
    printf("PASS slider=%u shade=%u bright=%u restored=%u\n",setting,dark,bright,output);
 }
 K70Ambient::State cold;
 cold.manual(2200);
 for(unsigned i=0;i<90;i++) assert(!cold.update(i*50000000ull,0,true,1500000000ull));
 assert(cold.adjusted(cold.level(0))==2200);
 puts("PASS cam21 cold start, 5 slider positions, 10980 monotonic points, wake/auto toggle and lux replay");
}
