#!/usr/bin/env python3
"""
Build a self-contained Apple Silicon (arm64) macOS Desktop App bundle (`MedCurator.app`)
for MedCurator using only built-in macOS tools (`osacompile`, `lipo`, `sips`, `iconutil`, `codesign`).
"""
from __future__ import annotations
import plistlib
import shutil
import struct
import subprocess
import tempfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
DIST.mkdir(exist_ok=True)
APP = DIST / "MedCurator.app"
ZIP_OUT = DIST / "MedCurator_macOS_arm64.zip"


def build_icon_icns(dest_icns: Path) -> None:
    w = h = 512
    buf = bytearray(w * h * 4)
    cx = cy = w / 2.0
    rad, pad = 104.0, 24.0
    for y in range(h):
        for x in range(w):
            dx = max(abs(x - cx) - (w / 2 - pad - rad), 0.0)
            dy = max(abs(y - cy) - (h / 2 - pad - rad), 0.0)
            dist = (dx * dx + dy * dy) ** 0.5
            if dist > rad + 1.5:
                continue
            alpha = int(max(0.0, min(1.0, (rad + 1.0 - dist))) * 255)
            t = (x * 0.55 + y * 0.45) / w
            r = int(30 * (1 - t) + 13 * t + (22 if 0.25 < t < 0.75 else 0))
            g = int(58 * (1 - t) + 148 * t + (24 if 0.25 < t < 0.75 else 0))
            b = int(138 * (1 - t) + 168 * t + (55 if 0.2 < t < 0.7 else 0))
            ux, uy = (x - cx) / 140.0, (y - cy) / 140.0
            d1 = abs(ux) * 0.72 + abs(uy + 0.34) * 1.35
            d2 = abs(ux) * 0.72 + abs(uy - 0.06) * 1.35
            d3 = abs(ux) * 0.72 + abs(uy - 0.42) * 1.35
            if d1 < 0.62 or (0.46 < d2 < 0.62 and uy > -0.08) or (0.46 < d3 < 0.62 and uy > 0.28):
                if d1 < 0.62 and ((abs(ux) < 0.095 and abs(uy + 0.34) < 0.22) or (abs(uy + 0.34) < 0.065 and abs(ux) < 0.28)):
                    r, g, b = 16, 185, 129
                else:
                    r, g, b = 255, 255, 255
            idx = (y * w + x) * 4
            buf[idx : idx + 4] = bytes([min(255, r), min(255, g), min(255, b), alpha])

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    raw = b"".join(b"\x00" + bytes(buf[y * w * 4 : (y + 1) * w * 4]) for y in range(h))
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")

    with tempfile.TemporaryDirectory() as td:
        iconset = Path(td) / "AppIcon.iconset"
        iconset.mkdir()
        p512 = iconset / "icon_512x512.png"
        p512.write_bytes(png)
        for sz in (16, 32, 64, 128, 256):
            subprocess.run(["sips", "-z", str(sz), str(sz), str(p512), "--out", str(iconset / f"icon_{sz}x{sz}.png")], check=True, stdout=subprocess.DEVNULL)
            subprocess.run(["sips", "-z", str(sz * 2), str(sz * 2), str(p512), "--out", str(iconset / f"icon_{sz}x{sz}@2x.png")], check=True, stdout=subprocess.DEVNULL)
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(dest_icns)], check=True)


def main() -> None:
    if APP.exists():
        shutil.rmtree(APP)
    applescript = '''
on run
    set appPath to POSIX path of (path to me)
    set resApp to appPath & "Contents/Resources/app"
    set cmd to "RES_APP=" & quoted form of resApp & "; DATA_DIR=\\"$HOME/Library/Application Support/MedCurator\\"; mkdir -p \\"$DATA_DIR\\"; PORT=18765; LOG_FILE=\\"$HOME/Library/Logs/medcurator.log\\"; if ! /usr/bin/curl -fsS http://127.0.0.1:${PORT}/api/health >/dev/null 2>&1; then MEDCURATOR_DATA_DIR=\\"$DATA_DIR\\" MEDCURATOR_PORT=\\"$PORT\\" /usr/bin/nohup /usr/bin/python3 \\"$RES_APP/server.py\\" >>\\"$LOG_FILE\\" 2>&1 </dev/null & for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do if /usr/bin/curl -fsS http://127.0.0.1:${PORT}/api/health >/dev/null 2>&1; then break; fi; /bin/sleep 0.15; done; fi; /usr/bin/open http://127.0.0.1:${PORT}"
    do shell script cmd
end run
'''
    with tempfile.NamedTemporaryFile(suffix=".applescript", mode="w", delete=False) as f:
        f.write(applescript)
        scpt = Path(f.name)
    subprocess.run(["/usr/bin/osacompile", "-o", str(APP), str(scpt)], check=True)
    scpt.unlink(missing_ok=True)

    applet = APP / "Contents" / "MacOS" / "applet"
    archs = subprocess.check_output(["/usr/bin/lipo", "-archs", str(applet)]).decode().split()
    if len(archs) > 1 and "arm64" in archs:
        tmp = DIST / "applet_arm64"
        subprocess.run(["/usr/bin/lipo", str(applet), "-thin", "arm64", "-output", str(tmp)], check=True)
        shutil.move(str(tmp), str(applet))
        applet.chmod(0o755)

    res_app = APP / "Contents" / "Resources" / "app"
    (res_app / "static").mkdir(parents=True, exist_ok=True)
    for fn in ("server.py", "hardguards.py", "rulebook.py"):
        shutil.copy2(ROOT / fn, res_app / fn)
    shutil.copy2(ROOT / "static" / "index.html", res_app / "static" / "index.html")

    assets = APP / "Contents" / "Resources" / "Assets.car"
    if assets.exists():
        assets.unlink()
    build_icon_icns(APP / "Contents" / "Resources" / "applet.icns")

    plist_path = APP / "Contents" / "Info.plist"
    with plist_path.open("rb") as f:
        pl = plistlib.load(f)
    pl.pop("CFBundleIconName", None)
    pl["CFBundleIconFile"] = "applet.icns"
    pl["CFBundleName"] = "MedCurator"
    pl["CFBundleDisplayName"] = "MedCurator"
    pl["CFBundleIdentifier"] = "org.medcurator.ntpstudio"
    pl["CFBundleShortVersionString"] = "1.0.0"
    with plist_path.open("wb") as f:
        plistlib.dump(pl, f)

    subprocess.run(["/usr/bin/codesign", "--force", "--deep", "--sign", "-", str(APP)], check=True)
    if ZIP_OUT.exists():
        ZIP_OUT.unlink()
    subprocess.run(["/usr/bin/ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", str(APP), str(ZIP_OUT)], check=True)
    print(f"Built {APP} and {ZIP_OUT}")


if __name__ == "__main__":
    main()
