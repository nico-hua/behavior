"""Classify only the calibrated, central face of a sign in a fresh eye image."""
import numpy as np


def classify(image):
    if image is None:
        return "unknown", 0.
    pixels = np.asarray(image)
    if pixels.ndim != 3 or pixels.shape[2] < 3 or min(pixels.shape[:2]) < 24:
        return "unknown", 0.
    h, w = pixels.shape[:2]
    crop = pixels[3*h//8:5*h//8, 3*w//8:5*w//8, :3].astype(float)
    r, g, b = np.moveaxis(crop, -1, 0)
    def fraction(channel, other):
        return float(np.mean((channel > 55) & (channel > 1.45 * other) & (channel > 1.35 * b)))
    green, red = fraction(g, r), fraction(r, g)
    if green >= .65 and red < .04:
        return "green", green
    if red >= .65 and green < .04:
        return "red", red
    return "unknown", max(green, red)
