"""Compare each multipart region in reading order without logging book text."""


def image_only_evidence(details, comparisons):
    """Reconcile receipt, checkpoint and finished EPUB by chapter and part.

    Do not count the implicit first part, note icons or distinct files.
    A legacy receipt without a photo count can still use the verified chapter.
    """
    expected = {(d["ordinal"], d["part"]): d for d in details if d["part"] > 1}
    observed = {(r["ordinal"], r["part"]): r for r in comparisons if r["part"] > 1}
    locations, issues = [], []
    for key in sorted(expected.keys() | observed.keys()):
        receipt, row = expected.get(key, {}), observed.get(key, {})
        if not (receipt.get("image_only") or row.get("image_only")):
            continue
        count = row.get("expected", {}).get("images")
        wanted = receipt.get("images")
        if wanted is None and receipt and not receipt["characters"] and not receipt["note_characters"]:
            wanted = receipt["image_refs"]
        found = row.get("actual", {}).get("images")
        entry = dict(ordinal=key[0], part=key[1], images=wanted, actual=found)
        locations.append(entry)
        if not receipt or receipt["characters"] or receipt["note_characters"] or not wanted:
            issues.append(dict(entry, reason="receipt"))
        elif not row.get("image_only") or count != wanted:
            issues.append(dict(entry, reason="checkpoint_or_missing_comparison"))
        elif row["issues"] or found != wanted:
            issues.append(dict(entry, reason="output"))
    return dict(expected=len(locations), matched=len(locations)-len(issues),
                locations=locations, issues=issues)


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
