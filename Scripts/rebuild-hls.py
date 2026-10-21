#!/usr/bin/env python3
"""Rebuild hls.o in the shipped static frameworks, preserving every other object.

Usage: python3 Scripts/rebuild-hls.py /path/to/FFmpeg-n6.1
The regular BuildFFmpeg plugin also applies the same patch for full builds.
"""
import argparse
import plistlib
import re
import shutil
import subprocess
import tempfile
from pathlib import Path


def run(*args, **kwargs):
    return subprocess.check_output(args, text=True, **kwargs).strip()


parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("source", type=Path)
args = parser.parse_args()
source = args.source.resolve()
root = Path(__file__).resolve().parents[1]
if run("git", "rev-parse", "HEAD", cwd=source) != "d4ff0020b40b524a490cf62eccbd3a318f4c0e58":
    parser.error("Expected the original FFmpeg n6.1 source revision")
frameworks = root / "Sources/Libavformat.xcframework"
info = plistlib.loads((frameworks / "Info.plist").read_bytes())
sdks = {"macos": "macosx", "ios": "iphoneos", "tvos": "appletvos", "xros": "xros"}
simulators = {"ios": "iphonesimulator", "tvos": "appletvsimulator", "xros": "xrsimulator"}
versions = {"macos": "10.15", "ios": "13.0", "tvos": "13.0", "xros": "1.0"}
with tempfile.TemporaryDirectory(prefix="ffmpeg-hls-") as temp:
    temp = Path(temp)
    (temp / "libavformat").mkdir()
    (temp / "libavutil").mkdir()
    original = run("git", "show", "HEAD:libavformat/hls.c", cwd=source)
    (temp / "libavformat/hls.c").write_text(original + "\n")
    run("patch", "-p1", "-i", str(root / "Plugins/BuildFFmpeg/patch/FFmpeg/0001-hls-segment-metadata.patch"), cwd=temp)
    for library in info["AvailableLibraries"]:
        identifier = library["LibraryIdentifier"]
        platform = library["SupportedPlatform"]
        variant = library.get("SupportedPlatformVariant")
        framework = frameworks / identifier / "Libavformat.framework"
        sdk = simulators[platform] if variant == "simulator" else sdks[platform]
        if variant == "maccatalyst":
            sdk = "macosx"
        sysroot = run("xcrun", "--sdk", sdk, "--show-sdk-path")
        shutil.copy(root / "Sources/Libavutil.xcframework" / identifier / "Libavutil.framework/Headers/avconfig.h", temp / "libavutil/avconfig.h")
        binaries = []
        for arch in library["SupportedArchitectures"]:
            # Universal frameworks share a config.h; select architecture macros
            # for this object instead of inheriting the last packaged architecture.
            config = (framework / "Headers/config.h").read_text()
            for macro, enabled in {"ARCH_AARCH64": arch.startswith("arm64"),
                                   "ARCH_X86": arch == "x86_64", "ARCH_X86_64": arch == "x86_64"}.items():
                config = re.sub(rf"#define {macro} [01]", f"#define {macro} {int(enabled)}", config)
            (temp / "config.h").write_text(config)
            suffix = "-simulator" if variant == "simulator" else ""
            if variant == "maccatalyst":
                suffix = "-macabi"
            version = "14.0" if variant == "maccatalyst" else versions[platform]
            target = f"{arch}-apple-{platform}{version}{suffix}"
            run("xcrun", "--sdk", sdk, "clang", "-target", target, "-isysroot", sysroot,
                "-O3", "-fPIC", "-DHAVE_AV_CONFIG_H", "-Wno-pointer-sign",
                "-I", str(temp), "-I", str(framework / "Headers"),
                "-I", str(root / "Sources/fftools/include"), "-I", str(source),
                "-I", str(source / "libavformat"), "-c", str(temp / "libavformat/hls.c"),
                "-o", str(temp / "hls.o"))
            binary = temp / f"{arch}.a"
            run("lipo", str(framework / "Libavformat"), "-thin", arch, "-output", str(binary))
            if "hls.o" not in run("ar", "-t", str(binary)).splitlines():
                raise RuntimeError(f"Missing hls.o in {identifier}/{arch}")
            run("ar", "-r", str(binary), str(temp / "hls.o"))
            binaries.append(str(binary))
        # Replace the framework only after all its architectures compiled.
        run("lipo", "-create", *binaries, "-output", str(temp / "patched.a"))
        shutil.copy(temp / "patched.a", framework / "Libavformat")
        print(f"Updated {identifier}", flush=True)
