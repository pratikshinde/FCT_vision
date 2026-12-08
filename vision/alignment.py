"""Register the live PCB image to the saved camera reference."""
from __future__ import annotations

from dataclasses import replace

import cv2
import numpy as np

from .config import GLOW_REACH, Rect, VisionConfig
from .detect import Observation, crop, observe

MIN_INLIERS = 18
RETRY_INTERVAL_S = 0.3
ANCHOR_RADIUS = 10
MIN_ANCHORS = 8


def _corners(rect: Rect) -> list[tuple[int, int]]:
    x, y, w, h = rect
    return [(x, y), (x + w - 1, y), (x + w - 1, y + h - 1), (x, y + h - 1)]


def _inspection_regions(cfg: VisionConfig) -> list[Rect]:
    """Landmarks and all pixels used to read the LEDs."""
    regions = list(cfg.landmarks)
    for led in cfg.leds.values():
        regions.append(led.roi)
        if led.mode in ("core_ring", "glow"):
            x, y, w, h = led.roi
            r = cfg.core_ring.ring_outer if led.mode == "core_ring" else GLOW_REACH
            regions.append((x + w // 2 - r, y + h // 2 - r, 2 * r + 1, 2 * r + 1))
    return regions


def _texture_anchors(
    reference: np.ndarray, footprint: np.ndarray, regions: list[Rect], area: float
) -> list[tuple[Rect, np.ndarray]]:
    """Select distributed board details away from LEDs and the fixed guide boxes."""
    mask = np.zeros(reference.shape, np.uint8)
    cv2.fillConvexPoly(mask, footprint.astype(np.int32), 255)
    for x, y, w, h in regions:
        cv2.rectangle(mask, (x, y), (x + w - 1, y + h - 1), 0, thickness=-1)
    width = 2 * ANCHOR_RADIUS + 1
    anchor_mask = cv2.erode(mask, np.ones((width + 4, width + 4), np.uint8))
    points = cv2.goodFeaturesToTrack(
        reference, maxCorners=24, qualityLevel=0.02, minDistance=max(24, (area / 50) ** 0.5),
        mask=anchor_mask,
    )
    if points is None:
        return []
    rects = [
        (int(x) - ANCHOR_RADIUS, int(y) - ANCHOR_RADIUS, width, width)
        for x, y in np.rint(points.reshape(-1, 2))
    ]
    return [(rect, crop(reference, rect).copy()) for rect in rects]


class BoardTracker:
    """Keep the reference fixed and realign frames only when the board moves."""

    def __init__(
        self, reference: np.ndarray, cfg: VisionConfig, templates: list[np.ndarray]
    ) -> None:
        self.cfg = cfg
        self.templates = templates
        self.size = (cfg.width, cfg.height)
        regions = _inspection_regions(cfg)
        corners = [point for rect in regions for point in _corners(rect)]
        self.footprint = cv2.convexHull(np.asarray(corners, dtype=np.float32))
        self.area = cv2.contourArea(self.footprint, oriented=True)
        self.anchors = _texture_anchors(reference, self.footprint, regions, self.area)
        self.scale = min(1.0, 800 / max(self.size))
        self.features = cv2.SIFT.create(nfeatures=1400)
        self.matcher = cv2.BFMatcher(cv2.NORM_L2)
        reduced = self._reduce(reference)
        mask = np.zeros(reduced.shape, np.uint8)
        cv2.fillConvexPoly(mask, np.rint(self.footprint * self.scale).astype(np.int32), 255)
        self.keypoints, self.descriptors = self.features.detectAndCompute(reduced, mask)
        self.pose: np.ndarray | None = None
        self.retry_at = 0.0

    def _reduce(self, gray: np.ndarray) -> np.ndarray:
        if self.scale == 1.0:
            return gray
        return cv2.resize(gray, None, fx=self.scale, fy=self.scale, interpolation=cv2.INTER_AREA)

    def _estimate(self, frame: np.ndarray) -> np.ndarray | None:
        if self.descriptors is None or len(self.descriptors) < MIN_INLIERS:
            return None
        gray = self._reduce(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY))
        keypoints, descriptors = self.features.detectAndCompute(gray, None)
        if descriptors is None or len(descriptors) < MIN_INLIERS:
            return None
        pairs = self.matcher.knnMatch(self.descriptors, descriptors, k=2)
        matches = [a for a, b in pairs if a.distance < 0.75 * b.distance]
        if len(matches) < MIN_INLIERS:
            return None
        src_pts = [self.keypoints[m.queryIdx].pt for m in matches]
        source = np.asarray(src_pts, dtype=np.float32) / self.scale
        dst_pts = [keypoints[m.trainIdx].pt for m in matches]
        target = np.asarray(dst_pts, dtype=np.float32) / self.scale
        pose, mask = cv2.findHomography(source, target, cv2.RANSAC, 3.0 / self.scale)
        if pose is None or mask is None or not np.isfinite(pose).all():
            return None
        inliers = source[mask.ravel().astype(bool)]
        if len(inliers) < max(MIN_INLIERS, 0.5 * len(matches)):
            return None
        if cv2.contourArea(cv2.convexHull(inliers)) < 0.1 * self.area:
            return None

        # A perspective transform is usable only when the full inspection area is visible.
        denominator = self.footprint[:, 0] @ pose[2, :2] + pose[2, 2]
        if not (np.all(denominator > 0) or np.all(denominator < 0)):
            return None
        projected = cv2.perspectiveTransform(self.footprint, pose)
        width, height = self.size
        if not np.isfinite(projected).all() or not cv2.isContourConvex(projected):
            return None
        if not 0.25 <= cv2.contourArea(projected, oriented=True) / self.area <= 4:
            return None
        if np.any(projected < 0) or np.any(projected[..., 0] > width - 1):
            return None
        if np.any(projected[..., 1] > height - 1):
            return None
        return pose

    def _read_aligned(
        self, frame: np.ndarray, pose: np.ndarray
    ) -> tuple[np.ndarray, Observation]:
        aligned = cv2.warpPerspective(
            frame, pose, self.size, flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP
        )
        if len(self.anchors) < MIN_ANCHORS:
            return aligned, observe(aligned, self.cfg, self.templates)
        gray = cv2.cvtColor(aligned, cv2.COLOR_BGR2GRAY)
        matched = sum(
            cv2.matchTemplate(crop(gray, rect), template, cv2.TM_CCOEFF_NORMED).item() >= 0.65
            for rect, template in self.anchors
        )
        if matched < 0.75 * len(self.anchors):
            return aligned, Observation(None)
        return aligned, observe(aligned, self.cfg)

    def read(self, frame: np.ndarray, stamp: float) -> tuple[np.ndarray, Observation]:
        """Return the image used for judging and its LED observation."""
        direct = observe(frame, self.cfg, self.templates)
        if direct.pattern is not None:
            self.pose = None
            return frame, direct
        if self.pose is not None:
            aligned, obs = self._read_aligned(frame, self.pose)
            if obs.pattern is not None:
                return aligned, replace(obs, realigned=True)
        if stamp >= self.retry_at:
            self.retry_at = stamp + RETRY_INTERVAL_S
            pose = self._estimate(frame)
            if pose is not None:
                aligned, obs = self._read_aligned(frame, pose)
                if obs.pattern is not None:
                    self.pose = pose
                    return aligned, replace(obs, realigned=True)
        return frame, direct
