// SPDX-License-Identifier: GPL-3.0-or-later
// Resolve request identity once per shutter press, before work can queue up.
// A real settings ID may legitimately differ from the stream capture ID.
static int64_t k70_positive_id22(id value) {
    return [value isKindOfClass:NSNumber.class] && [value longLongValue] > 0 ? [value longLongValue] : 0;
}
static NSDictionary *k70_snapshot_request22(NSDictionary *opts, int64_t active) {
    NSString *capture = k70_sym_cfstring("kFigCaptureStreamMetadata_CaptureID", @"CaptureID");
    NSString *sync = k70_sym_cfstring("kFigCaptureStreamMetadata_SynchronizedStreamsCaptureID",
                                      @"SynchronizedStreamsCaptureID");
    NSString *bracket = k70_sym_cfstring("kFigCaptureStreamMetadata_BracketedCaptureSequenceNumber",
                                         @"BracketedCaptureSequenceNumber");
    NSMutableDictionary *out = [NSMutableDictionary dictionary];
    for (NSString *key in @[@"StillImageCaptureType", @"CaptureType", sync, bracket])
        if (opts[key]) out[key] = opts[key];
    int64_t cid = k70_positive_id22(opts[capture]) ?: k70_positive_id22(opts[@"CaptureID"]);
    int64_t sid = k70_positive_id22(opts[@"SettingsID"]);
    int64_t settings = k70_positive_id22(opts[@"CaptureSettingsID"]);
    if (!cid) cid = sid ?: settings ?: active;
    if (cid > 0) {
        out[capture] = out[@"CaptureID"] = @(cid);
        out[@"SettingsID"] = @(sid ?: settings ?: cid);
        out[@"CaptureSettingsID"] = @(settings ?: sid ?: cid);
    }
    return [out copy];
}
