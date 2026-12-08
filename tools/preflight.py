"""Get the camera ready before the app starts: re-align if the board moved, show what is lit.

    python tools/preflight.py variants/wlc_live

Exit code 0 when the board is aligned. The previous alignment is kept in
recordings/alignment_backup/. Nothing else may be using the camera.
"""
import argparse
import shutil
import subprocess
import sys
import time
from pathlib import Path

import cv2
from realign_variant import grab

from vision.config import load_config
from vision.detect import load_templates, observe

ATTEMPTS = 3


def look(variant_dir: Path):
    cfg, _ = load_config(variant_dir / "vision.json")
    reference = cv2.imread(str(variant_dir / "reference.png"), cv2.IMREAD_GRAYSCALE)
    frame = grab(cfg.camera, cfg.width, cfg.height)
    return observe(frame, cfg, load_templates(reference, cfg))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("variant_dir", type=Path)
    variant_dir = parser.parse_args().variant_dir

    seen = look(variant_dir)
    if seen.pattern is None:
        print("Camera: the board has moved, re-aligning...")
        backup = Path("recordings/alignment_backup")
        backup.mkdir(parents=True, exist_ok=True)
        for name in ("vision.json", "reference.png"):
            shutil.copy2(variant_dir / name, backup / name)
        script = Path(__file__).with_name("realign_variant.py")
        for attempt in range(1, ATTEMPTS + 1):
            command = [sys.executable, str(script), str(variant_dir)]
            if subprocess.run(command, check=False).returncode == 0:
                break
            if attempt < ATTEMPTS:
                time.sleep(3)  # the phone may still be focusing
        seen = look(variant_dir)
    if seen.pattern is None:
        print("Camera: could not align. Show the whole board, in focus, and run this again.")
        return 1
    lit = ", ".join(f"{name} {colour}" for name, colour in seen.pattern.items()) or "none"
    print(f"Camera: board aligned. LEDs lit now: {lit}")
    if not seen.pattern:
        print("Camera: no lit LED seen. Is the PCB powered?")
    return 0


if __name__ == "__main__":
    sys.exit(main())
