// SPDX-License-Identifier: GPL-3.0-or-later
// Both scaler matching and allocation must interpret the same configuration.
static unsigned k70_number23(id field) {
    return [field isKindOfClass:NSNumber.class] ? [field unsignedIntValue] : 0;
}
static K70Output18 k70_requested23(unsigned channel, NSDictionary *config) {
    if (![config isKindOfClass:NSDictionary.class]) config = nil;
    unsigned w = k70_number23(config[@"Width"]) ?: k70_number23(config[@"OutputWidth"]);
    unsigned h = k70_number23(config[@"Height"]) ?: k70_number23(config[@"OutputHeight"]);
    unsigned fmt = k70_number23(config[@"PixelFormat"]) ?: k70_number23(config[@"OutputPixelFormat"]);
    return k70_output18(channel, w >= 64 && w <= 4896 ? w : 1280,
                        h >= 64 && h <= 4896 ? h : 720, fmt ?: K70_PIXFMT_420F);
}
