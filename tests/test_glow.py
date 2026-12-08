import numpy as np

from vision.detect import classify_glow, glow_features

BOARD = (80, 130, 20)  # BGR of the green solder mask


def picture(core=None, halo=None):
    frame = np.full((101, 101, 3), BOARD, np.uint8)
    yy, xx = np.mgrid[-50:51, -50:51]
    dist = np.hypot(xx, yy)
    if halo:
        frame[dist <= 24] = halo
    if core:
        frame[dist <= 12] = core
    return classify_glow(*glow_features(frame, (50, 50)))


def test_lit_leds_are_read_by_core_and_tint():
    assert picture(core=(250, 250, 255), halo=(120, 100, 200)) == "red"
    assert picture(core=(230, 255, 230), halo=(60, 230, 40)) == "green"


def test_unlit_leds_stay_off_even_in_bright_light():
    assert picture() is None
    assert picture(core=(205, 215, 210)) is None  # white package
    assert picture(core=(252, 252, 252)) is None  # glare on the package, no coloured light
