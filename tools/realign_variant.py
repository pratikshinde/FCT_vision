"""Move a variant's LED and mounting-hole boxes to where the board is now.

    python tools/realign_variant.py variants/wlc_live --camera 1

Matches the saved reference.png to a live frame (SIFT + RANSAC), moves every box with it and
saves the live frame as the new reference. An overlay image is written for checking by eye.
Stop the app first if it is using the same camera.
"""
import argparse
import json
from pathlib import Path

import cv2
import numpy as np

MIN_INLIERS = 60


def grab(camera: int, width: int, height: int) -> np.ndarray:
    cap = cv2.VideoCapture(camera, cv2.CAP_DSHOW)
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    frames = [frame for ok, frame in (cap.read() for _ in range(40)) if ok]
    cap.release()
    if len(frames) < 20 or frames[-1].shape[:2] != (height, width):
        raise SystemExit(f"camera {camera} did not deliver {width}x{height} frames")
    return frames[-1]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("variant_dir", type=Path)
    parser.add_argument("--camera", type=int, help="camera number; default: the configured one")
    parser.add_argument("--overlay", type=Path, default=Path("recordings/realign_overlay.png"))
    args = parser.parse_args()
    config_path = args.variant_dir / "vision.json"
    reference_path = args.variant_dir / "reference.png"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    camera = config["camera"] if args.camera is None else args.camera
    old = cv2.imread(str(reference_path))
    new = grab(camera, config["width"], config["height"])

    sift = cv2.SIFT_create(8000)
    k1, d1 = sift.detectAndCompute(cv2.cvtColor(old, cv2.COLOR_BGR2GRAY), None)
    k2, d2 = sift.detectAndCompute(cv2.cvtColor(new, cv2.COLOR_BGR2GRAY), None)
    if d2 is None or len(k2) < MIN_INLIERS:
        raise SystemExit("the live picture has too little detail; is the board in view?")
    good = [a for a, b in cv2.BFMatcher().knnMatch(d1, d2, k=2) if a.distance < 0.75 * b.distance]
    if len(good) < MIN_INLIERS:
        raise SystemExit(f"only {len(good)} matches with the reference; nothing changed")
    src = np.float32([k1[m.queryIdx].pt for m in good])
    dst = np.float32([k2[m.trainIdx].pt for m in good])
    matrix, mask = cv2.findHomography(src, dst, cv2.RANSAC, 3.0)
    if matrix is None or mask.sum() < MIN_INLIERS:
        raise SystemExit("could not align the reference to the live picture; nothing changed")
    inside = mask.ravel().astype(bool)
    moved = cv2.perspectiveTransform(src[inside][None], matrix)[0]
    error = float(np.median(np.linalg.norm(moved - dst[inside], axis=1)))

    def move(rect: list[int]) -> list[int]:
        x, y, w, h = rect
        centre = np.float32([[[x + w / 2, y + h / 2]]])
        cx, cy = cv2.perspectiveTransform(centre, matrix)[0, 0]
        result = [round(float(cx) - w / 2), round(float(cy) - h / 2), w, h]
        if not (0 <= result[0] <= config["width"] - w and 0 <= result[1] <= config["height"] - h):
            raise SystemExit("a box would fall outside the picture; nothing changed")
        return result

    config["camera"] = camera
    config["landmarks"] = [move(r) for r in config["landmarks"]]
    for led in config["leds"].values():
        led["roi"] = move(led["roi"])
    cv2.imwrite(str(reference_path), new)
    config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")

    for name, led in config["leds"].items():
        x, y, w, h = led["roi"]
        cv2.rectangle(new, (x, y), (x + w, y + h), (0, 255, 255), 1)
        cv2.putText(new, name[3:], (x, y - 3), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 255, 255), 1)
    for x, y, w, h in config["landmarks"]:
        cv2.rectangle(new, (x, y), (x + w, y + h), (255, 0, 255), 2)
    args.overlay.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(args.overlay), new)
    print(f"camera {camera}: {int(inside.sum())} matches, median error {error:.2f} px")
    print(f"check the boxes in {args.overlay}")


if __name__ == "__main__":
    main()
