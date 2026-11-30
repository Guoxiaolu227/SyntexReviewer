"""Source-preserving Markdown paragraph extraction (no Markdown re-serialization)."""
from __future__ import annotations

import re
from markdown_it import MarkdownIt

REFERENCE = re.compile(r"^(?:\d+[.\s]+)?(?:references|bibliography|literature cited)\s*$", re.I)


def paragraphs(text):
    lines = text.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    tokens = MarkdownIt("commonmark", {"html": True}).enable("table").parse(text)
    protected_lines = set()
    math_open = False
    code_lines = {i for t in tokens if t.type in {"fence", "code_block"} and t.map for i in range(*t.map)}
    # Block math is not parsed by CommonMark. Recognize its delimiters separately.
    for i, line in enumerate(lines):
        if i in code_lines:
            continue
        stripped = line.strip()
        if stripped.startswith("$$"):
            protected_lines.add(i)
            if stripped.count("$$") % 2:
                math_open = not math_open
        elif stripped == r"\[":
            math_open = True
            protected_lines.add(i)
        elif stripped == r"\]":
            protected_lines.add(i)
            math_open = False
        elif math_open:
            protected_lines.add(i)
    section = []
    reference_level = None
    blocks, skipped = [], []
    nested = 0
    for i, token in enumerate(tokens):
        if token.type in {"bullet_list_open", "ordered_list_open", "blockquote_open"}:
            nested += 1
        elif token.type in {"bullet_list_close", "ordered_list_close", "blockquote_close"}:
            nested -= 1
        if token.type == "heading_open":
            title = tokens[i + 1].content
            level = int(token.tag[1:])
            section = [(lev, name) for lev, name in section if lev < level] + [(level, title)]
            if reference_level is not None and level <= reference_level:
                reference_level = None
            if REFERENCE.match(title):
                reference_level = level
        if token.type in {"fence", "code_block", "html_block", "table_open"} and token.map:
            skipped.append({"lines": [token.map[0] + 1, token.map[1]], "reason": token.type})
        if token.type != "paragraph_open" or not token.map:
            continue
        first, last = token.map
        raw = text[offsets[first]:offsets[last]]
        reason = None
        if reference_level is not None:
            reason = "references"
        elif nested:
            reason = "list_or_blockquote_structure"
        elif any(j in protected_lines for j in range(first, last)):
            reason = "display_math"
        elif re.match(r"\s*(?:!\[|(?:Figure|Table|Fig\.)\s*\d+\b)", raw, re.I):
            reason = "image_or_caption"
        elif re.match(r"\s*(?:\[\^[^]]+\]:|\[[^]]+\]:)", raw):
            reason = "link_or_footnote_definition"
        elif len(re.findall(r"\b[A-Za-z]{2,}\b", raw)) < 5:
            reason = "not_english_prose"
        if reason:
            skipped.append({"lines": [first + 1, last], "reason": reason})
            continue
        # Keep internal newlines; discard only surrounding whitespace from the replaceable span.
        left = len(raw) - len(raw.lstrip())
        right = len(raw.rstrip())
        start, end = offsets[first] + left, offsets[first] + right
        blocks.append({"paragraph_id": f"p{len(blocks)+1:05d}", "start": start, "end": end,
                       "line_start": first + 1, "line_end": last,
                       "section": [name for _, name in section], "text": text[start:end]})
    return blocks, skipped
