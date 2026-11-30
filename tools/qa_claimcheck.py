"""Check PDF page coverage, structured elements, references and local image assets.

These diagnostics establish extraction integrity, not scientific validity or version identity.
"""
from __future__ import annotations

import argparse
import collections
import csv
import hashlib
import html
import json
import re
from pathlib import Path

import fitz


def normalize(text):
    return " ".join(re.findall(r"[a-z0-9]+", html.unescape(re.sub(r"<[^>]+>", " ", text)).lower()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    root = args.project_root.resolve()
    rows = list(csv.DictReader((root / "data/metadata/papers.csv").open(encoding="utf-8-sig")))
    results = []
    for row in rows:
        paper_id = row["paper_id"]
        folder = root / "data/papers/original" / paper_id / "mineru"
        files = list(folder.glob("*_content_list.json"))
        if not files:
            results.append({"paper_id": paper_id, "status": "missing_pdf_or_parse"})
            continue
        if len(files) != 1:
            raise ValueError(f"Ambiguous content lists for {paper_id}")
        blocks = json.loads(files[0].read_text(encoding="utf-8"))
        markdown = (folder / "full.md").read_text(encoding="utf-8")
        norm_md = normalize(markdown)
        with fitz.open(folder.parent / "source.pdf") as pdf:
            pages = len(pdf)
            pdf_texts = [page.get_text(sort=True) for page in pdf]
        blocks_by_page = collections.defaultdict(list)
        for block in blocks:
            blocks_by_page[block["page_idx"]].append(block)
        missing_pages = sorted(set(range(pages)) - set(blocks_by_page))
        bad_pages = sorted(set(blocks_by_page) - set(range(pages)))
        element_checks = []
        for index, block in enumerate(blocks):
            kind = block["type"]
            if kind in {"equation", "ref_text"}:
                value = block.get("text", "")
            elif kind == "table":
                value = block.get("table_body", "")
            elif kind == "text":
                value = block.get("text", "")
            else:
                continue
            if not value.strip():
                continue
            norm_value = normalize(value)
            present = value.strip() in markdown or (bool(norm_value) and norm_value in norm_md)
            element_checks.append({"block_index": index, "type": kind, "page": block["page_idx"] + 1,
                                   "in_markdown": present, "preview": re.sub(r"\s+", " ", value)[:160]})
        links = re.findall(r"!\[[^\]]*\]\(([^)]+)\)", markdown)
        local_links = [link for link in links if not re.match(r"https?://", link)]
        missing_images = [link for link in local_links if not (folder / link).is_file()]
        per_page = []
        for page_index in range(pages):
            page_blocks = blocks_by_page.get(page_index, [])
            extracted = " ".join(block.get("text", "") for block in page_blocks
                                 if block["type"] in {"text", "ref_text"})
            # A diagnostic for missing paragraphs/column order; equations and tables are checked above.
            pdf_words = set(re.findall(r"[a-z]{3,}", pdf_texts[page_index].lower()))
            extracted_words = set(re.findall(r"[a-z]{3,}", html.unescape(extracted).lower()))
            coverage = len(pdf_words & extracted_words) / len(pdf_words) if pdf_words else None
            per_page.append({"page": page_index + 1, "block_count": len(page_blocks),
                             "pdf_word_set_coverage": round(coverage, 4) if coverage is not None else None,
                             "contains_table_or_figure": any(b["type"] in {"table", "image", "chart"} for b in page_blocks)})
        counts = collections.Counter(block["type"] for block in blocks)
        unmatched = [e for e in element_checks if not e["in_markdown"]]
        result = {
            "paper_id": paper_id,
            "status": "passed_automated_integrity" if not (missing_pages or bad_pages or missing_images or unmatched) else "needs_check",
            "pdf_pages": pages,
            "content_list": files[0].relative_to(root).as_posix(),
            "content_list_sha256": hashlib.sha256(files[0].read_bytes()).hexdigest(),
            "element_counts": dict(counts), "checked_elements": len(element_checks),
            "missing_elements_from_markdown": unmatched,
            "missing_pdf_pages": [p + 1 for p in missing_pages], "out_of_range_pages": bad_pages,
            "local_image_links": len(local_links), "missing_local_images": missing_images,
            "page_diagnostics": per_page,
            "low_pdf_word_coverage_pages": [p for p in per_page if p["pdf_word_set_coverage"] is not None and p["pdf_word_set_coverage"] < 0.65],
            "method_headings": [{"page": b["page_idx"] + 1, "heading": b.get("text", "")}
                                for b in blocks if b.get("text_level") and re.search(
                                    r"method|framework|proposed|approach|retention|experimen|evaluat|results", b.get("text", ""), re.I)],
            "automated_only": True,
        }
        (folder.parent / "extraction_qa.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        results.append(result)
    output = root / "data/metadata/extraction_qa.json"
    output.write_text(json.dumps({"description": "Automated page/element/asset integrity; not visual or semantic certification.", "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    for item in results:
        print(item["paper_id"], item["status"], "missing_blocks", len(item.get("missing_elements_from_markdown", [])),
              "missing_images", len(item.get("missing_local_images", [])), "pages", item.get("pdf_pages"))


if __name__ == "__main__":
    main()
