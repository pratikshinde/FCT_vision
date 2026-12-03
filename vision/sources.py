"""Frame sources with the same read() interface: live camera or a looped video file."""
from __future__ import annotations

import time
from pathlib import Path

import cv2
import numpy as np

from .config import VisionConfig


class VideoSource:
    """Plays a recorded video as if it were a live camera.

    Frames are resized to the configured frame size (ROIs live in that coordinate
    system), paced to the video's frame rate, and the video loops at the end.
    """

    def __init__(self, path: Path, cfg: VisionConfig) -> None:
        self.cap = cv2.VideoCapture(str(path))
        if not self.cap.isOpened():
            raise RuntimeError(f"Cannot open video: {path}")
        self.size = (cfg.width, cfg.height)
        fps = self.cap.get(cv2.CAP_PROP_FPS)
        self.period = 1.0 / fps if fps and fps > 1 else 1.0 / cfg.fps
        self._next = time.monotonic()
        self.resized_from: tuple[int, int] | None = None

    def read(self) -> tuple[bool, np.ndarray | None]:
        ok, frame = self.cap.read()
        if not ok:
            self.cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            ok, frame = self.cap.read()
            if not ok:
                return False, None
        if (frame.shape[1], frame.shape[0]) != self.size:
            self.resized_from = (frame.shape[1], frame.shape[0])
            frame = cv2.resize(frame, self.size, interpolation=cv2.INTER_AREA)
        self._next += self.period
        delay = self._next - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        else:
            self._next = time.monotonic()
        return True, frame

    def release(self) -> None:
        self.cap.release()
