"""Rectify only fully visible artwork. Never fill missing pixels from a reference."""
from io import BytesIO

from tools.reader_cover import dimensions


def extract(reference, product):
    import cv2 as cv
    import numpy as np
    from PIL import Image

    def decode(data):
        dimensions(data)
        with Image.open(BytesIO(data)) as im:
            return np.asarray(im.convert("RGB"))

    ref, src = map(decode, (reference, product))
    h, w = ref.shape[:2]
    H, W = src.shape[:2]
    if max(W, H) > 6000 or min(H, W) <= min(h, w):
        return {"status": "UNSUITABLE_SIZE"}, None
    sift = cv.SIFT_create(nfeatures=3000, contrastThreshold=0.025)
    def features(im):
        return sift.detectAndCompute(cv.cvtColor(im, cv.COLOR_RGB2GRAY), None)

    left, a = features(ref)
    right, b = features(src)
    if min(len(left), len(right)) < 16:
        return {"status": "NO_FEATURES"}, None
    pairs = cv.BFMatcher().knnMatch(a, b, k=2)
    good = [m for m, n in pairs if m.distance < 0.73 * n.distance]
    row = {"matches": len(good)}
    if len(good) < 16:
        return dict(row, status="TOO_FEW_MATCHES"), None
    x = np.float32([left[m.queryIdx].pt for m in good])
    y = np.float32([right[m.trainIdx].pt for m in good])
    matrix, mask = cv.findHomography(x, y, cv.RANSAC, 3)
    if matrix is None:
        return dict(row, status="UNSTABLE_GEOMETRY"), None
    points = x[mask.ravel() > 0]
    coverage = cv.contourArea(cv.convexHull(points)) / (w*h)
    row.update(inliers=len(points), coverage=round(coverage, 3))
    if len(points) < max(16, len(good)*.55) or coverage < .30:
        return dict(row, status="LOCAL_MATCH_ONLY"), None
    corners = np.float32([[0, 0], [w-1, 0], [w-1, h-1], [0, h-1]])
    quad = cv.perspectiveTransform(corners[None], matrix)[0]
    if (not cv.isContourConvex(quad) or cv.contourArea(quad, oriented=True) <= 0
            or not np.isfinite(quad).all() or (quad < 0).any() or (quad > [W-1, H-1]).any()):
        return dict(row, status="INCOMPLETE_OR_INVALID_BOUNDS"), None
    edges = np.linalg.norm(np.roll(quad, -1, axis=0)-quad, axis=1)
    ratios = edges / [w, h, w, h]
    scale = min(ratios)
    row.update(width=int(w*scale), height=int(h*scale))
    if scale <= 1.02 or max(ratios) > scale * 1.24:
        return dict(row, status="NO_GAIN_OR_EXCESSIVE_SKEW"), None
    # Sample the candidate at native crop resolution, with the same aspect as the reference.
    size = (row["width"], row["height"])
    dst = corners * ((np.array(size)-1) / [w-1, h-1])
    result = cv.warpPerspective(src, cv.getPerspectiveTransform(quad, dst.astype("float32")), size, flags=cv.INTER_LANCZOS4)
    def small(im):
        return cv.GaussianBlur(cv.resize(im, (128, 192), interpolation=cv.INTER_AREA), (5, 5), 1.2)

    diff = cv.absdiff(small(result), small(ref))
    worst = float(diff.reshape(12, 16, 8, 16, 3).mean(axis=(1, 3, 4)).max())
    row.update(mean_error=round(float(diff.mean()), 2), worst_tile=round(worst, 2))
    # Distinguish gradual lighting falloff from local labels or changed lettering.
    delta = small(result).astype("float32") - small(ref)
    detail = np.abs(delta - cv.GaussianBlur(delta, (0, 0), 5))
    local = float(detail.reshape(12, 16, 8, 16, 3).mean(axis=(1, 3, 4)).max())
    row.update(detail_error=round(local, 2))
    if diff.mean() > 6 or worst > 20 or local > 12 or np.max(diff) > 70:
        return dict(row, status="OVERLAY_OR_ARTWORK_DIFFERENCE"), None
    def sharpness(rgb):
        return cv.Laplacian(cv.cvtColor(rgb, cv.COLOR_RGB2GRAY), cv.CV_64F).var()
    baseline = sharpness(cv.resize(ref, size, interpolation=cv.INTER_CUBIC))
    row["edge_ratio"] = round(sharpness(result) / max(baseline, 1), 2)
    if row["edge_ratio"] < 1.05:
        return dict(row, status="NO_DETAIL_GAIN"), None
    output = BytesIO()
    Image.fromarray(result).save(output, "PNG")
    return dict(row, status="CLEAN_CANDIDATE"), output.getvalue()
