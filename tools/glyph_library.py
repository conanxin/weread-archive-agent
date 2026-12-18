"""Local opt-in collection of verified images. No book text or candidate imports."""
import argparse
from contextlib import closing
from hashlib import sha256
import io
import json
from pathlib import Path
import sqlite3
from zipfile import ZipFile

from tools.inline_glyphs import is_han, read_map, read_preserve


def source_id(path):
    info = json.loads((path / "catalog.json").read_bytes())
    value = info["book"].get("formal_book_id")
    if not isinstance(value, (str, int)) or not str(value).strip():
        raise ValueError("MISSING_BOOK_ID")
    return str(value).strip()


def report_id(report, explicit=None):
    for parent in report.resolve().parents:
        if (parent / "catalog.json").is_file():
            found = source_id(parent)
            if explicit is not None and found != explicit:
                raise ValueError("BOOK_ID_MISMATCH")
            return found
    if not explicit or not explicit.strip():
        raise ValueError("MISSING_BOOK_ID")
    return explicit.strip()


def pixel_key(raw):
    """Ignore compression, transparent margins and white padding, never resize."""
    from PIL import Image, ImageOps
    with Image.open(io.BytesIO(raw)) as im:
        w, h = im.size
        if max(w, h) > 256 or not .35 <= w / h <= 1.8 or getattr(im, "is_animated", False):
            raise ValueError("NOT_SINGLE_GLYPH")
        rgba = im.convert("RGBA")
        white = Image.new("RGB", im.size, "white")
        white.paste(rgba, mask=rgba.getchannel("A"))
        ink = ImageOps.invert(white.convert("L"))
        box = ink.getbbox()
        if not box:
            raise ValueError("BLANK_GLYPH")
        crop = ink.crop(box)
        return sha256(bytes(str(crop.size), "ascii") + crop.tobytes()).hexdigest()


def _collect(directory):
    labels = read_map(directory / "glyph-map.json")
    keep = directory / "glyph-preserve.json"
    read_preserve(keep if keep.exists() else None, labels)
    needed = {key for key, char in labels.items() if char}
    for path in sorted((directory / "chapters").glob("*.epub")):
        if not needed:
            break
        if not path.stem.isdecimal():
            continue
        with ZipFile(path) as archive:
            for info in archive.infolist():
                if info.is_dir() or info.file_size > 2_000_000:
                    continue
                if Path(info.filename).suffix.lower() not in {".jpg", ".jpeg", ".gif", ".png", ".bmp", ".webp"}:
                    continue
                raw = archive.read(info)
                key = sha256(raw).hexdigest()
                if key in needed:
                    yield key, labels[key], pixel_key(raw), raw
                    needed.remove(key)
    if needed:
        raise ValueError(f"MISSING_GLYPH_IMAGES: {len(needed)}")


def build(db, books):
    """Refresh selected book IDs together, including corrections and removals."""
    db.parent.mkdir(parents=True, exist_ok=True)
    seen = set()
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("""CREATE TABLE IF NOT EXISTS verified(
            book TEXT NOT NULL, digest TEXT NOT NULL, label TEXT NOT NULL,
            pixels TEXT NOT NULL, raw BLOB NOT NULL, PRIMARY KEY(book, digest))""")
        for directory in books:
            book = source_id(directory)
            if book in seen:
                raise ValueError("DUPLICATE_BOOK_ID")
            seen.add(book)
            con.execute("DELETE FROM verified WHERE book=?", (book,))
            con.executemany("INSERT INTO verified VALUES(?,?,?,?,?)",
                            ((book, *row) for row in _collect(directory)))
    return library(db)[1]


def library(db, exclude=None):
    """Quarantine contradictory images, including copies with different encodings."""
    pool, labels, books, count = {}, {}, set(), 0
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as con:
        for book, digest, label, pixels, raw in con.execute(
                "SELECT book,digest,label,pixels,raw FROM verified ORDER BY book,digest"):
            if book == exclude:
                continue
            if not is_han(label) or sha256(raw).hexdigest() != digest or pixel_key(raw) != pixels:
                raise ValueError("INVALID_LIBRARY_ENTRY")
            count += 1
            books.add(book)
            labels.setdefault(pixels, set()).add(label)
            pool.setdefault(pixels, (label, raw))
    conflicts = {p for p, chars in labels.items() if len(chars) > 1}
    usable = {p: pair for p, pair in pool.items() if p not in conflicts}
    return usable, {"books": len(books), "rows": count, "images": len(usable),
                    "characters": len({c for c, _ in usable.values()}),
                    "conflicts": len(conflicts), "duplicates": count - len(pool)}, conflicts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("build", "status"))
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--book", type=Path, action="append")
    args = parser.parse_args()
    if args.command == "build":
        if not args.book:
            parser.error("build requires at least one --book")
        stats = build(args.db, args.book)
    else:
        stats = library(args.db)[1]
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()
