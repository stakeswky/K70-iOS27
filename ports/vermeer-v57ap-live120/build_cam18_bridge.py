"""Build the K70 landscape render bridge in a private checkout; leave previous builds intact."""
from pathlib import Path
import difflib, os, shutil, subprocess, sys

PORT = Path(__file__).resolve().parent
REF = PORT.parents[1] / "build/vermeer-v57ap/full-bringup/gpu-addon-work/r2-20261216-1044-c/UniXNU"
OUT = Path("/Volumes/data2/dev/K70-iOS27-build-cache-20261217/cam18-bridge")
SOURCE = Path(".cache/gpu-reference/metal2vulkan")
REL = "crates/metal2vulkan-runtime/src/buffer_texture.rs"


def patch_runtime(src):
    # The frame has landscape coordinates. Only the turned plane touches physical memory.
    # The existing implementation checks both pitches, including a 12800-byte row it
    # never stores. Preserve all actual storage bounds, and refuse linear CPU/blit views.
    anchor = "    covers_its_row(texture).map_err(|problem| refusal_error(call, problem.into()))?;"
    assert src.count(anchor) == 1
    src = src.replace(anchor, """    // K70 panel: BGRA8 frame in a physical portrait IOSurface.
    let k70_panel = matches!(texture.call, BufferTextureCall::IoSurfacePlane { .. })
        && texture.layout.extent == [3200, 1440, 1]
        && matches!(rotation, 1 | 3 | 4)
        && texture.texel_bytes == 4
        && texture.offset == 0
        && (1440 * 4..3200 * 4).contains(&texture.bytes_per_row);
    if !k70_panel {
        covers_its_row(texture).map_err(|problem| refusal_error(call, problem.into()))?;
    }
    // plan_buffer_texture below still checks pitch, alignment and the last stored byte.""")
    old = '        self.span().end <= self.buffer.length()'
    assert src.count(old) == 1
    return src.replace(old, '''        self.layout.row_bytes <= self.layout.row_pitch
            && self.span().end <= self.buffer.length()''')


def main():
    os.umask(0o077)
    assert os.path.ismount("/Volumes/data2") and shutil.disk_usage('/Volumes/data2').free > 20 << 30
    os.environ["PATH"] = f"{Path.home()}/.cargo/bin:/opt/homebrew/opt/llvm@22/bin:" + os.environ["PATH"]
    os.environ["CARGO_NET_OFFLINE"] = "true"
    for d in ('scripts/data', 'build/adreno-metal-bridge', '.cache/gpu-reference', 'drivers'):
        (OUT/d).mkdir(exist_ok=True, parents=True)
    for f in ('scripts/data/gpu-metal-vulkan-inputs.json','build/adreno-metal-bridge/Cargo.lock'):
        shutil.copy2(REF/f, OUT/f)
    shutil.copytree(REF/'drivers/AdrenoMetal',OUT/'drivers/AdrenoMetal', dirs_exist_ok=True)
    if not (OUT/SOURCE).exists():
        subprocess.run(['git','clone','-q','--local','--no-hardlinks',str(REF/SOURCE),str(OUT/SOURCE)],check=True)
    before = (REF/SOURCE/REL).read_text()
    after = patch_runtime(before)
    diff = ''.join(difflib.unified_diff(before.splitlines(True), after.splitlines(True),'a/'+REL,'b/'+REL))
    name = '0031-k70-portrait-plane.patch'
    (OUT/'drivers/AdrenoMetal/bridge/patches'/name).write_text(diff)
    builder = (REF/'scripts/build-adreno-metal-bridge.py').read_text()
    end = "'0030-spare-image-blocks-give-room.patch']]"
    assert builder.count(end) == 1
    (OUT/'scripts/build-adreno-metal-bridge.py').write_text(builder.replace(end,end[:-2]+", '"+name+"']]"))
    subprocess.run([sys.executable,'scripts/build-adreno-metal-bridge.py','--target','ios27'],cwd=OUT,check=True)
    assert (OUT/SOURCE/REL).read_text() == after
    # Use the very same iOS ABI adapter and symbol list as the qualified plugin builder.
    b = (REF/'scripts/build-adreno-metal-plugin.py').read_text()
    import ast
    names = ast.literal_eval(b.split('link_extra, PAC_RENAMES = [], ')[1].split('\nif IOS27:')[0])
    subprocess.run(['llvm-objcopy',*[f'--redefine-sym={k}={v}' for k,v in names.items()],
                    'build/adreno-metal-bridge/ios27/libadreno_metal_bridge.a','libadreno_metal_bridge_pac.a'],cwd=OUT,check=True)


if __name__ == '__main__':
    main()
