"""Build variants/wlc from the populated all-LEDs-off photo.

Run after (re)recording: python tools/build_wlc_variant.py <reference_clip.mp4>

The LED body positions (pixels in board_populated_off.webp, 960 x 1280) were read from
the silkscreen labels and verified by overlay on the video. The photo is aligned to the
camera view with SIFT + RANSAC, so the config follows the camera if it is repositioned.
"""
import json
import sys
from pathlib import Path

import cv2
import numpy as np

SRC = Path(__file__).resolve().parent.parent / "variants" / "wlc"
# Optional second argument: write the config for a differently framed recording elsewhere.
OUT = Path(sys.argv[2]) if len(sys.argv) > 2 else SRC
STILL = cv2.imread(str(SRC / "board_populated_off.webp"))

# Fitted LEDs: designator -> body centre in the photo.
# LED20 / LED3 are the two stacked LEDs at the bottom left: LED20 above, LED3 ("RED") below.
LEDS = {
    "LED12": (297, 87), "LED13": (518, 80), "LED11": (135, 212), "LED14": (520, 240),
    "LED15": (527, 420), "LED16": (528, 517), "LED10": (140, 468), "LED2": (170, 730),
    "LED8": (278, 730), "LED5": (245, 842), "LED7": (385, 922), "LED4": (255, 1010),
    "LED6": (385, 1118), "LED20": (270, 1168), "LED3": (262, 1207),
}
# Pads with no LED fitted on this board (recorded for the sequence file, never monitored).
UNPOPULATED = {"LED1": (88, 100), "LED9": (88, 285), "LED17": (92, 432)}
# Mounting holes: high contrast, away from every LED; used to detect a moved camera/board.
LANDMARKS = [(895, 65), (462, 1225)]
ROI, LM = 30, 40


def homography(frame):
    sift = cv2.SIFT_create(8000)
    k1, d1 = sift.detectAndCompute(cv2.cvtColor(STILL, cv2.COLOR_BGR2GRAY), None)
    k2, d2 = sift.detectAndCompute(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), None)
    if frame.mean() < 8 or d2 is None or len(k2) < 60:
        raise SystemExit(
            "The recording has no usable picture (black or blank). Check that the Iriun window "
            "shows the board, close other programs using the camera, then record again."
        )
    good = [a for a, b in cv2.BFMatcher().knnMatch(d1, d2, k=2) if a.distance < 0.75 * b.distance]
    src = np.float32([k1[g.queryIdx].pt for g in good])
    dst = np.float32([k2[g.trainIdx].pt for g in good])
    H, mask = cv2.findHomography(src, dst, cv2.RANSAC, 4.0)
    if H is None or mask.sum() < 60:
        raise SystemExit("could not align the photo to the video")
    return H, int(mask.sum())


def main(clip: str) -> None:
    cap = cv2.VideoCapture(clip)
    cap.set(cv2.CAP_PROP_POS_FRAMES, int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) // 2)
    ok, frame = cap.read()
    if not ok:
        raise SystemExit(f"cannot read {clip}")
    height, width = frame.shape[:2]
    H, inliers = homography(frame)

    def project(p):
        return cv2.perspectiveTransform(np.float32([[p]]), H)[0, 0]

    def rect(p, size):
        x, y = project(p)
        return [round(x - size / 2), round(y - size / 2), size, size]

    # Keep the camera number and match limit already chosen for this setup.
    previous = json.loads((OUT / "vision.json").read_text(encoding="utf-8")) if (OUT / "vision.json").exists() else {}
    config = {
        "variant": "WLC", "camera": previous.get("camera", 0), "port": "COM5",
        "width": width, "height": height,
        "fps": 30, "settle_ms": 100, "sample_ms": 300, "stable_frames": 3,
        "max_gap_ms": 150, "max_trace_ms": 120000,
        "landmark_score": previous.get("landmark_score", 0.75),
        "landmarks": [rect(p, LM) for p in LANDMARKS],
        "leds": {
            name: {"roi": rect(p, ROI), "v_min": 200, "s_min": 70, "on_px": 25,
                   "colour_fraction": 0.6, "mode": "core_ring"}
            for name, p in LEDS.items()
        },
        "hue_ranges": {"red": [[0, 12], [165, 179]], "green": [[35, 95]]},
    }
    if "core_ring" in previous:
        config["core_ring"] = previous["core_ring"]
    (OUT / "vision.json").write_text(json.dumps(config, indent=2), encoding="utf-8")
    positions = {
        "leds": {k: [round(float(v), 1) for v in project(p)] for k, p in LEDS.items()},
        "unpopulated": {k: [round(float(v), 1) for v in project(p)] for k, p in UNPOPULATED.items()},
    }
    (OUT / "led_positions_video.json").write_text(json.dumps(positions, indent=2), encoding="utf-8")
    cv2.imwrite(str(OUT / "reference.png"), frame)
    print(f"wrote {OUT} ({width}x{height}, {inliers} alignment inliers)")


if __name__ == "__main__":
    main(sys.argv[1])
