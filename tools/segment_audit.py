"""Compare each multipart region in reading order without logging book text."""


def segments(chapter):
    bounds = chapter.boundaries
    # The writer normally leaves part 1 unwrapped and marks parts 2..N.
    if not bounds:
        bounds = [("1", "implicit", 0, 0, 0, len(chapter.text), len(chapter.images))]
    elif bounds[0][0] != "1":
        first = bounds[0]
        bounds = [("1", "implicit", 0, 0, 0, first[3], first[4]), *bounds]
    for marker, tag, depth, start, a, end, b in bounds:
        images = [(key, offset - start) for key, offset in chapter.images[a:b]]
        yield (marker, tag, depth), chapter.text[start:end], images


def compare_segments(source, output):
    """Report missing, unexpected or changed parts, including zero-text plates."""
    from itertools import zip_longest
    if not source.boundaries and not output.boundaries:
        return []
    rows = []
    for number, pair in enumerate(zip_longest(segments(source), segments(output)), 1):
        expected, actual = pair
        row = {"ordinal": source.ordinal, "part": number, "issues": []}
        for key, part in (("expected", expected), ("actual", actual)):
            if part is not None:
                identity, text, images = part
                row[key] = {"characters": len(text), "images": len(images),
                            "marker": identity[0] if identity[0].isdecimal() else "invalid"}
        row["image_only"] = bool(expected and not expected[1] and expected[2])
        if expected is None or actual is None:
            row["issues"].append("missing" if actual is None else "unexpected")
        else:
            if expected[0] != actual[0]:
                row["issues"].append("boundary")
            if expected[1] != actual[1]:
                row["issues"].append("text")
            for index, (left, right) in enumerate(zip_longest(expected[2], actual[2]), 1):
                if left != right:
                    row["first_image_difference"] = index
                    if left is None or right is None:
                        reason = "image_count"
                    elif left[0] != right[0]:
                        reason = "image_content_or_order"
                    else:
                        reason = "image_position"
                    row["issues"].append(reason)
                    break
        rows.append(row)
    return rows
