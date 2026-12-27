"""A separate, verified reading-order cover, never a numbered chapter."""
from hashlib import sha256
from io import BytesIO

PAGE = "wr-front-page"
IMAGE = "wr-front-image"


def load_cover(path):
    if path is None:
        return None
    try:
        from PIL import Image
    except ImportError as exc:
        raise ValueError("COVER_NEEDS_PILLOW") from exc
    try:
        data = path.read_bytes()
        with Image.open(BytesIO(data)) as im:
            ext = {"JPEG": "jpg", "PNG": "png"}[im.format]
            im.load()
            return ext, data
    except (KeyError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ValueError("COVER_INVALID") from exc


def page(ext):
    return ('<html xmlns="http://www.w3.org/1999/xhtml"><head><title>封面</title></head>'
            '<body style="margin:0;text-align:center">'
            f'<img src="wr-front.{ext}" alt="封面" style="width:100%;max-height:98vh;object-fit:contain"/>'
            '</body></html>').encode()


def metadata(cover, manifest):
    if not cover:
        return ""
    ext, data = cover
    mime = "image/jpeg" if ext == "jpg" else "image/png"
    manifest.extend([
        f'<item id="{IMAGE}" href="wr-front.{ext}" media-type="{mime}" properties="cover-image"/>',
        f'<item id="{PAGE}" href="wr-front.xhtml" media-type="application/xhtml+xml"/>',
    ])
    return (f'<meta name="cover" content="{IMAGE}"/>'
            f'<meta name="wr-front-sha256" content="{sha256(data).hexdigest()}"/>')


def separate(z, package, manifest, spine):
    """Exclude only our exact generated front matter from content comparisons."""
    meta = {e.get("name"): e.get("content") for e in package.iter() if e.get("name")}
    if PAGE not in manifest and IMAGE not in manifest and "wr-front-sha256" not in meta:
        return None
    image = manifest.get(IMAGE, {})
    href = image.get("href", "")
    if (href not in ("wr-front.jpg", "wr-front.png") or
            image.get("media-type") != ("image/jpeg" if href.endswith(".jpg") else "image/png") or
            image.get("properties") != "cover-image" or meta.get("cover") != IMAGE or
            manifest.get(PAGE, {}).get("href") != "wr-front.xhtml" or
            manifest.get(PAGE, {}).get("media-type") != "application/xhtml+xml" or
            spine[:1] != [PAGE] or spine.count(PAGE) != 1 or
            z.read("OEBPS/wr-front.xhtml") != page(href.split(".")[-1]) or
            sha256(z.read("OEBPS/" + href)).hexdigest() != meta.get("wr-front-sha256")):
        raise ValueError("COVER_MISMATCH")
    spine.pop(0)
    del manifest[PAGE], manifest[IMAGE]
    return meta["wr-front-sha256"]
