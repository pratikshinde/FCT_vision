"""Append-only evidence: every request/reply pair, plus an image for failures."""
from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import cv2
import numpy as np


class EvidenceLog:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)

    def save_image(self, image: np.ndarray) -> str | None:
        key = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        path = self.directory / f"{key}.jpg"
        return str(path) if cv2.imwrite(str(path), image) else None

    def record(self, request: dict[str, Any], reply: dict[str, Any]) -> None:
        entry = {"utc": datetime.now(UTC).isoformat(), "request": request, "reply": reply}
        with (self.directory / "results.jsonl").open("a", encoding="utf-8") as out:
            out.write(json.dumps(entry) + "\n")
