#include <cassert>
#include <cstdio>
#include "K70CameraHalPolicy.h"
#include "K70BacklightPolicy.h"
#include "K70AmbientPolicy.h"
int main() {
    K70StreamLifecycle lc{};
    k70_lifecycle_init(&lc);
    for (unsigned i=0;i<1000;++i) {
        uint64_t old=0, fresh=0;
        assert(k70_lifecycle_commit_start(&lc,true,&old));
        assert(k70_enter_generation22(&lc,old,false));
        assert(k70_lifecycle_stop(&lc));
        assert(k70_lifecycle_commit_start(&lc,true,&fresh));
        assert(!k70_enter_generation22(&lc,old,false));
        assert(k70_enter_generation22(&lc,fresh,false));
        k70_leave_generation22(&lc,old);
        assert(!k70_enter_generation22(&lc,fresh,false));
        assert(k70_enter_generation22(&lc,fresh,true));
        k70_leave_generation22(&lc,fresh);
        assert(k70_enter_generation22(&lc,fresh,false));
        assert(k70_lifecycle_stop(&lc));
    }
    using Source=K70BacklightPolicy::Source;
    K70BacklightPolicy::State policy;
    K70Ambient::State ambient;
    assert(!policy.ignoreEcho(Source::Nits,800,0));
    for (unsigned i=0;i<30;++i) ambient.update(i*50000000ull,102734,true,0);
    auto pick=policy.evaluate(Source::Slider,1900,2000000000ull);
    ambient.manual(pick.effectiveGoal);
    assert(ambient.selected==1900);
    assert(!policy.ignoreEcho(Source::Slider,231,ambient.selected));
    assert(!policy.ignoreEcho(Source::Brightness,0,ambient.selected));
    unsigned level=1900;
    for(unsigned i=0;i<150;++i) {
        uint64_t t=2000000000ull+50000000ull*i;
        if (!policy.ignoreEcho(i%2 ? Source::Nits : Source::Brightness,350,ambient.selected))
            level=policy.evaluate(Source::Brightness,350,t).effectiveGoal;
        auto event=ambient.update(t,102734,true,policy.sliderHoldoffUntilNs);
        if(event)level=event;
        assert(level==1900);
    }
    assert(policy.holdoffIgnoredCount==150);
    for(unsigned i=0;i<90;++i) {
        auto event=ambient.update(10000000000ull+i*50000000ull,4000,true,0);
        if(event)level=event;
    }
    assert(level<1900 && level>=25);
    for(unsigned i=0;i<90;++i) {
        auto event=ambient.update(15000000000ull+i*50000000ull,102734,true,0);
        if(event)level=event;
    }
    assert(level==1900);
    policy.onDisplayPower(false);
    assert(!policy.ignoreEcho(Source::Nits,300,ambient.selected));
    auto wake=policy.evaluate(Source::Nits,300,22000000000ull);
    assert(wake.wakeTriggered);
    puts("PASS 1000 generation changes, 150 echoes, ALS shade/return, power and slider");
}
