import cv2
import numpy as np
import pytest

from vision.config import VisionConfig
from vision.detect import load_templates
from vision.synth import make_frame, synthetic_config


@pytest.fixture
def cfg() -> VisionConfig:
    return synthetic_config()


@pytest.fixture
def templates(cfg: VisionConfig) -> list[np.ndarray]:
    reference = cv2.cvtColor(make_frame(), cv2.COLOR_BGR2GRAY)
    return load_templates(reference, cfg)
