// SPDX-License-Identifier: GPL-3.0-or-later
// The K70 HAL already supplies processed SDR YUV, with its original capture ID.
// Skip ONLY the optional Photonic Engine prewarm on this route. Its render
// method still has to deliver an actual buffer to the native photo encoder.
static id k70_object21(id o,const char *name) {
    SEL s=sel_registerName(name);
    if (o && k70_sig21(class_getInstanceMethod(object_getClass(o),s),"@16@0:8"))
        return ((id(*)(id,SEL))objc_msgSend)(o,s);
    return nil;
}
static int64_t k70_sid21(id o) {
    SEL s=sel_registerName("settingsID");
    if (o && k70_sig21(class_getInstanceMethod(object_getClass(o),s),"q16@0:8"))
        return ((int64_t(*)(id,SEL))objc_msgSend)(o,s);
    return 0;
}
static BOOL k70_plain21(id arg) {
    id capture=k70_object21(arg,"captureSettings") ?: arg;
    SEL type=sel_registerName("captureType");
    if (capture && k70_sig21(class_getInstanceMethod(object_getClass(capture),type),"i16@0:8"))
        return ((int(*)(id,SEL))objc_msgSend)(capture,type)==1;
    int64_t sid=k70_sid21(arg);
    // Some prewarm requests carry only the Fig settings object.
    return sid>0 && sid==__atomic_load_n(&k70_plain_sid21,__ATOMIC_ACQUIRE);
}
static void k70_setup_still21(void) {
    Class node=objc_lookUpClass("BWPhotonicEngineNode");
    SEL pre=sel_registerName("handleStillImagePrewarmWithSettings:resourceConfig:forInput:");
    Method m=class_getInstanceMethod(node,pre);
    if (gK70OrigPhotonicRender && k70_sig21(m,"v40@0:8@16@24@32")) {
        void (*orig)(id,SEL,id,id,id)=(void (*)(id,SEL,id,id,id))method_getImplementation(m);
        method_setImplementation(m,imp_implementationWithBlock(^(id obj,id settings,id cfg,id input){
            if (k70_plain21(settings)) {
                fuxi_cam_log("[k70-still21] single YUV prewarm skipped id=%lld",(long long)k70_sid21(settings));
                return;
            }
            orig(obj,pre,settings,cfg,input);
        }));
        fuxi_cam_log("[k70-still21] single YUV route installed");
    }
    // Restore only the exact request matching this capture, before BW validates
    // it. Use +1 ownership for the initializer, and preserve all other inputs.
    SEL init=sel_registerName("initWithRequestedSettings:captureSettings:processingSettings:");
    Method create=class_getInstanceMethod(objc_lookUpClass("BWStillImageSettings"),init);
    if (k70_sig21(create,"@40@0:8@16@24@32")) {
        void *(*orig)(void *,SEL,id,id,id)=(void *(*)(void *,SEL,id,id,id))method_getImplementation(create);
        method_setImplementation(create,imp_implementationWithBlock(^void *(id obj,id req,id cap,id proc){
            if (!req && k70_plain21(cap)) {
                int64_t sid=k70_sid21(cap);
                id saved=k70_still_cache_lookup(sid);
                if (sid>0 && k70_sid21(saved)==sid) {
                    req=saved;
                    fuxi_cam_log("[k70-still21] restored request id=%lld",(long long)sid);
                }
            }
            return orig((__bridge void *)obj,init,req,cap,proc);
        }));
    }
    Class settings=objc_lookUpClass("FigCaptureStillImageSettings");
    if (settings) k70_hook_bool_pair(settings,"autoDeferredProcessingEnabled","setAutoDeferredProcessingEnabled:");
    Class iris=objc_lookUpClass("FigCaptureIrisStillImageSettings");
    if (iris) k70_hook_int_zero_pair(iris,"movieMode","setMovieMode:");
}
