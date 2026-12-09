"""Background detection from rendered slide images.

Why this exists: several metrics need to know the slide's *actual* background
color, but python-pptx can only read a background when it's a SOLID fill. Decks
with GRADIENT, PICTURE, or THEME-inherited backgrounds report no readable RGB, so
the XML path falls back to assuming white (255,255,255). That single wrong
assumption breaks:

  - color_contrast (structural.py): white text vs assumed-white bg -> 1:1 -> all
    runs "fail" -> 0.0, when the deck is actually white-on-dark-green (~10:1).
  - whitespace (aesthetics.py): can't tell "empty background" from "content on a
    colored background" -> counts the whole slide as background -> 0.0.

The fix: read the background from the RENDERED image instead of the XML. The
dominant color of the slide edges (which are almost always background, not
content) is a robust estimate that works for solid, gradient, picture, and theme
backgrounds alike.
"""

from __future__ import annotations

from typing import Optional, Tuple

import numpy as np
from PIL import Image


def detect_background_rgb(image_path: str, border_frac: float = 0.06) -> Tuple[int, int, int]:
    """Estimate the slide's background color from the rendered image.

    Samples a thin border frame around the slide edges (default outer 6%), which
    is overwhelmingly background rather than content, and returns the median RGB.
    Median (not mean) is robust to a logo or accent bar clipping the border.

    Works for solid, gradient, picture, and theme backgrounds because it reads
    pixels, not XML fill declarations.
    """
    arr = np.array(Image.open(image_path).convert("RGB"))
    h, w = arr.shape[:2]
    bh = max(1, int(h * border_frac))
    bw = max(1, int(w * border_frac))

    # Four border strips: top, bottom, left, right
    strips = [
        arr[:bh, :, :].reshape(-1, 3),
        arr[-bh:, :, :].reshape(-1, 3),
        arr[:, :bw, :].reshape(-1, 3),
        arr[:, -bw:, :].reshape(-1, 3),
    ]
    border_pixels = np.concatenate(strips, axis=0)
    med = np.median(border_pixels, axis=0)
    return (int(med[0]), int(med[1]), int(med[2]))


def is_background_pixel(arr: np.ndarray, bg_rgb: Tuple[int, int, int],
                        tolerance: float = 32.0) -> np.ndarray:
    """Boolean mask of pixels close to the background color, in RGB distance.

    Uses Euclidean RGB distance with a generous tolerance so a *gradient*
    background (whose pixels span a range around bg_rgb) still counts as
    background, while genuine content (text, charts, images) — which differs
    sharply from bg — does not.
    """
    bg = np.array(bg_rgb, dtype=np.float64)
    dist = np.sqrt(np.sum((arr.astype(np.float64) - bg) ** 2, axis=-1))
    return dist < tolerance
