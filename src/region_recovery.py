"""Crop a description from its OCR geometry and record spatial exclusions."""
import math

import cv2
import numpy as np
from PIL import Image


def rectangle(region):
    try:
        x1, y1, x2, y2 = map(float, region["bounding_box"])
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError("Invalid OCR bounding box") from error
    if not all(map(math.isfinite, (x1, y1, x2, y2))) or x2 <= x1 or y2 <= y1:
        raise ValueError("Invalid OCR bounding box")
    return x1, y1, x2, y2


def quadrilateral(region):
    try:
        points = np.asarray(region.get("polygon"), dtype=np.float32)
    except (TypeError, ValueError):
        return None
    if points.shape != (4, 2) or not np.isfinite(points).all() or np.abs(points).max() > 1e6:
        return None
    hull = cv2.convexHull(points).reshape(-1, 2)
    if len(hull) != 4 or cv2.contourArea(hull) < 12:
        return None
    # Opposite long edges remain adjacent in the hull even when the
    # right end of the top edge is below the left end of the bottom edge.
    edges = [(hull[i], hull[(i + 1) % 4]) for i in range(4)]
    lengths = [math.dist(*edge) for edge in edges]
    first = int(lengths[0] + lengths[2] < lengths[1] + lengths[3])
    top, bottom = sorted((edges[first], edges[first + 2]),
                         key=lambda edge: (edge[0][1] + edge[1][1]) / 2)
    tl, tr = sorted(top, key=lambda point: point[0])
    bl, br = sorted(bottom, key=lambda point: point[0])
    quad = np.asarray([tl, tr, br, bl], dtype=np.float32)
    width = (math.dist(tl, tr) + math.dist(bl, br)) / 2
    height = (math.dist(tl, bl) + math.dist(tr, br)) / 2
    if (height < 3 or width < height or tr[0] - tl[0] < width * .50
            or not cv2.isContourConvex(quad)):
        return None
    return quad


def rectangular_box(image, bounds, padding):
    x1, y1, x2, y2 = bounds
    box = (
        max(0, math.floor(x1 - padding)), max(0, math.floor(y1 - padding)),
        min(image.width, math.ceil(x2 + padding)), min(image.height, math.ceil(y2 + padding)),
    )
    if box[2] <= box[0] or box[3] <= box[1] or (box[2] - box[0]) * (box[3] - box[1]) > 8_000_000:
        raise ValueError("OCR crop is outside the image or too large")
    return box


def crop_description(image, region, neighbors=()):
    bounds = rectangle(region)
    x1, y1, x2, y2 = bounds
    polygon = quadrilateral(region)
    if polygon is not None:
        outside = (polygon < 0).any() or (polygon[:, 0] > image.width).any() or (polygon[:, 1] > image.height).any()
        delta = np.abs(np.array(bounds) - np.r_[polygon.min(axis=0), polygon.max(axis=0)])
        if outside or delta.max() > max(4, (y2 - y1) * .25):
            polygon = None
    padding = 0 if polygon is not None else min(12, max(2, round((y2 - y1) * .08)))
    box = rectangular_box(image, bounds, padding)
    origin = np.array(box[:2], dtype=np.float32)
    pixels = np.array(image.crop(box).convert("RGB"))
    if polygon is None:
        target = np.array([[x1, y1], [x2, y1], [x2, y2], [x1, y2]], dtype=np.float32)
    else:
        target = polygon
    masked = []
    overlaps = []
    for other in neighbors:
        if other.get("region_id") == region.get("region_id"):
            continue
        try:
            a, b, c, d = rectangle(other)
        except ValueError:
            continue
        if c <= box[0] or a >= box[2] or d <= box[1] or b >= box[3]:
            continue
        other_polygon = quadrilateral(other)
        if other_polygon is None:
            other_polygon = np.array([[a,b], [c,b], [c,d], [a,d]], dtype=np.float32)
        area, intersection = cv2.intersectConvexConvex(target, other_polygon)
        entry = {"region_id": other.get("region_id"), "text": other.get("text")}
        if area > 0 and intersection is not None:
            overlaps.append(entry)
        # An intersecting region with its center inside the target is ambiguous.
        # Keep it visible and prevent automatic selection of the crop.
        center = tuple(other_polygon.mean(axis=0).tolist())
        if cv2.pointPolygonTest(target, center, False) >= 0:
            continue
        if area > cv2.contourArea(target) * .10:
            continue
        local = np.rint(other_polygon - origin).astype(np.int32)
        cv2.fillConvexPoly(pixels, local, (255, 255, 255))
        masked.append(entry)
    if polygon is not None:
        tl, tr, br, bl = polygon
        width = round(max(math.dist(tl, tr), math.dist(bl, br)))
        height = round(max(math.dist(tl, bl), math.dist(tr, br)))
        if width * height > 8_000_000 or min(width, height) < 3:
            raise ValueError("Invalid rectified crop size")
        target_corners = np.float32([[0, 0], [width-1, 0], [width-1, height-1], [0, height-1]])
        transform = cv2.getPerspectiveTransform(polygon - origin, target_corners)
        pixels = cv2.warpPerspective(pixels, transform, (width, height), borderValue=(255, 255, 255))
    provenance = {
        "source_region_id": region["region_id"],
        "method": "perspective" if polygon is not None else "rectangle_fallback",
        "crop_box": list(box),
        "source_polygon": polygon.tolist() if polygon is not None else None,
        "scene_padding_pixels": padding,
        "overlapping_regions": overlaps,
        "masked_neighbors": masked,
        "spatially_clean": all(entry in masked for entry in overlaps),
    }
    return Image.fromarray(pixels), provenance


def annotation_variants(crop):
    """Propose a split for isolated, unusually tall trailing ink."""
    gray = cv2.cvtColor(np.asarray(crop), cv2.COLOR_RGB2GRAY)
    if gray.shape[1] < gray.shape[0] * 4:
        return None
    _, ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    _, _, stats, _ = cv2.connectedComponentsWithStats(ink)
    height, width = gray.shape
    tall = [(x, y, w, h) for x, y, w, h, area in stats[1:]
            if x >= width * .72 and h >= height * .59 and w >= height * .40
            and area >= height * 3]
    if not tall:
        return None
    start = min(x for x, _, _, _ in tall)
    clipped = any(x + w >= width - 1 and y + h >= height - 1 for x, y, w, h in tall)
    # A blank vertical gap provides stronger evidence than an OCR suffix.
    blank = np.count_nonzero(ink[:, max(0, start - height // 3):start], axis=0)
    gaps = np.flatnonzero(blank <= 1)
    if len(gaps) < max(3, height // 18):
        return None
    split = int(start - len(blank) + gaps[-1])
    if split <= width * .70:
        return None
    return crop.crop((0, 0, split, height)), crop.crop((split, 0, width, height)), {
        "reason": "Isolated tall trailing ink may be a handwritten annotation",
        "rectified_bounds": [split, 0, width, height],
        "touches_crop_corner": bool(clipped),
        "requires_owner_confirmation": True,
    }
