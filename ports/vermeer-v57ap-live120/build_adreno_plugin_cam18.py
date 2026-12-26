"""Rebuild the K70 frontend and link the validated portrait-plane runtime."""
import json, os, sys
from pathlib import Path
import build_adreno_plugin_cam14 as base

port = Path(__file__).resolve().parent
patch14 = base.patch_frontend


cam23 = "--cam23" in sys.argv
cam21 = cam23 or "--cam21" in sys.argv
cam20 = cam21 or "--cam20" in sys.argv

def patch_frontend(text):
    text = patch14(text)
    anchor = ' pruneHeldImports(false,gone);\n gHeldImports['
    assert text.count(anchor) == 1
    text = text.replace(anchor, ''' // Video frames have bounded lifetimes. Let live consumers own imports and
 // leave weak lookups available, without a second strong reference per frame.
 static const bool camera = !strcmp(getprogname(),"cameracaptured");
 if(camera)return;
 pruneHeldImports(false,gone);
 gHeldImports[''')
    anchor = ' if(!texture){refuseSurface(5,surface,d,plane,start-(uintptr_t)base,row);return nil;}'
    assert text.count(anchor)==1
    text = text.replace(anchor, ''' if(isRenderServer() && d.width==3200 && d.height==1440) {
  static std::atomic<unsigned> n{0};
  if(n.fetch_add(1)<8) os_log(OS_LOG_DEFAULT,"[k70-rot18] plane=%zux%zu row=%zu rotation=%llu ok=%d",
     IOSurfaceGetWidth(surface),IOSurfaceGetHeight(surface),row,(unsigned long long)rotation,texture!=nil);
 }
''' + anchor)
    # Retain the dispatch source until process exit; a function-local ARC variable dies on return.
    anchor = '  dispatch_source_t source=dispatch_source_create(DISPATCH_SOURCE_TYPE_MEMORYPRESSURE,0,'
    assert text.count(anchor) == 1
    text = text.replace(anchor, '  static dispatch_source_t source=dispatch_source_create(DISPATCH_SOURCE_TYPE_MEMORYPRESSURE,0,')
    panel=(port/'K70PanelBridge18.inc').read_text()
    if cam20:
        a=panel.index('static bool send(')
        b=panel.index('    int rc = set(',a)
        open_service=panel[a:b].replace('static bool send(NSString *key, unsigned value)', 'static unsigned panelService()')
        panel=panel[:a]+open_service+"""    return svc;
}
static bool send(NSString *key, unsigned value) {
    unsigned svc=panelService();
    if (!svc) return false;
    using Set = int (*)(unsigned, CFStringRef, CFTypeRef);
    static void *kit=dlopen("/System/Library/Frameworks/IOKit.framework/IOKit", RTLD_LAZY|RTLD_LOCAL);
    static Set set=(Set)dlsym(kit,"IORegistryEntrySetCFProperty");
    if (!set) return false;
"""+panel[b:]
        anchor='static unsigned install(Class cls) {'
        assert panel.count(anchor)==1
        panel=panel.replace(anchor,(port/'K70PanelHandle20.inc').read_text()+anchor)
        panel=panel.replace('unsigned count = 0;', 'unsigned count = install20(cls);')
    if cam21:
        # DisplayBrightnessTarget is a computed target, never a new manual setting.
        old=' && ![key isEqual:@"DisplayBrightnessTarget"]'
        assert panel.count(old)==1
        panel=panel.replace(old,'')
        anchor=' NSData *metallib=compileMetalSource(source,compileArguments(options),&warnings,&failure);'
        assert text.count(anchor)==1
        text=text.replace(anchor,anchor+'''
 if (!strcmp(getprogname(),"PairLab")) {
  os_log(OS_LOG_DEFAULT,"[k70-metal21] PairLab source bytes=%lu library bytes=%lu",
    (unsigned long)source.length,(unsigned long)metallib.length);
 }
''')
    if cam23:
        from cam23_panel import patch_panel23
        panel = patch_panel23(panel)
    return '#include <math.h>\n' + text + '\n' + panel


if __name__ == '__main__':
    os.umask(0o077)
    bridge=base.D2_CACHE/'cam18-bridge'
    assert (bridge/'libadreno_metal_bridge_pac.a').is_file()
    for item in ['AdrenoPM4.o','RustPacBoundary.o','NativeAdrenoMetal.bundle']:
        dest=bridge/item
        if not dest.exists():
            dest.symlink_to(base.REF_PLUGIN/item)
        assert dest.resolve()==(base.REF_PLUGIN/item).resolve()
    base.REF_PLUGIN=bridge
    base.OUT=base.D2_CACHE/('adreno-plugin-cam23' if cam23 else 'adreno-plugin-cam21' if cam21 else 'adreno-plugin-cam20' if cam20 else 'adreno-plugin-cam18')
    base.patch_frontend=patch_frontend
    base.main()
    bundle=base.OUT/'NativeAdrenoMetal.bundle'
    binary=(bundle/'NativeAdrenoMetal').read_bytes()
    for marker in [b'k70-rot18', b'k70-panel18',b'fuxi-slider',b'k70-auto']:
        assert marker in binary
    if cam20: assert b'k70-panel20' in binary
    if cam21: assert b'k70-metal21' in binary
    if cam23: assert b'k70-panel23' in binary
    f=base.OUT/'trust.json'
    meta=json.loads(f.read_text())
    if cam23: meta['cam23_preference_refresh'] = True
    meta.update(cam21_anchor=cam21,cam20_handle=cam20,cam18_panel=True, cam18_portrait_plane=True,
                bridge_sha256=base.sha256_file(bridge/'libadreno_metal_bridge_pac.a'))
    f.write_text(json.dumps(meta,indent=2)+'\n')
