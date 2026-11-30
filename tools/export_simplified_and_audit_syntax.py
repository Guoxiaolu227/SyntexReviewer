"""Day 6: export finalized Simplified texts, build the paired-corpus manifest and audit syntactic dose.

Run from the repository root with the sentence_splitter venv:
    python tools/export_simplified_and_audit_syntax.py
"""
from __future__ import annotations

import csv
import hashlib
import json
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from transformation.sentence_splitter.markdown_source import paragraphs  # noqa: E402
from transformation.sentence_splitter.nlp import Parser, syntax  # noqa: E402

RUN_ROOT = ROOT / "transformation/sentence_splitter/runs/day4-2026-11-28-v2"
RESOURCES = ROOT / "transformation/sentence_splitter/resources"
META = ROOT / "data/metadata"
CROSS_VALIDATION_5 = ["a648X9AoL4", "ZHMYXfk4b1", "qNYYb4nOKA", "URI2aAQiQC", "wH36UKML4x"]
DAY8_PILOT_3 = ["a648X9AoL4", "qNYYb4nOKA", "URI2aAQiQC"]
CFG = {"long_sentence_words": 35}
METRICS = ["paragraph_count", "sentence_count", "mean_sentence_words", "mean_clauses_per_sentence",
           "mean_dependency_depth", "p90_dependency_depth", "max_dependency_depth"]


def sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_text_exact(path: Path) -> str:
    return path.read_bytes().decode("utf-8")


def percentile90(values):
    if not values:
        return 0.0
    ordered = sorted(values)
    # nearest-rank 90th percentile
    rank = max(1, -(-90 * len(ordered) // 100))
    return float(ordered[rank - 1])


class Cache:
    def __init__(self, parser):
        self.parser, self.store, self.parse_seconds, self.parsed = parser, {}, 0.0, 0

    def sentences(self, text):
        key = sha_bytes(text.encode("utf-8"))
        if key not in self.store:
            start = time.perf_counter()
            parsed = self.parser(text)
            stats = []
            for sentence in parsed:
                info = syntax(sentence["words"], text[sentence["start"]:sentence["end"]], CFG)
                stats.append({"words": info["word_count"], "clauses": info["clause_count_approx"],
                              "depth": info["dependency_depth"]})
            self.store[key] = stats
            self.parse_seconds += time.perf_counter() - start
            self.parsed += 1
        return self.store[key]


def summarize(paragraph_texts, cache):
    sents = [s for text in paragraph_texts for s in cache.sentences(text)]
    n = len(sents)
    depths = [s["depth"] for s in sents]
    return {"paragraph_count": len(paragraph_texts), "sentence_count": n,
            "mean_sentence_words": sum(s["words"] for s in sents) / n if n else 0.0,
            "mean_clauses_per_sentence": sum(s["clauses"] for s in sents) / n if n else 0.0,
            "mean_dependency_depth": sum(depths) / n if n else 0.0,
            "p90_dependency_depth": percentile90(depths), "max_dependency_depth": max(depths, default=0)}


def delta(o, s):
    out = {}
    for m in METRICS:
        d = s[m] - o[m]
        out[m] = {"original": o[m], "simplified": s[m], "delta": d,
                  "pct_change": (100.0 * d / o[m]) if o[m] else None}
    return out


def main():
    started = time.perf_counter()
    papers = list(csv.DictReader((META / "papers.csv").open(encoding="utf-8-sig", newline="")))
    frozen = [p for p in papers if p["original_file_status"] == "frozen"]
    assert len(frozen) == 17, f"expected 17 frozen papers, got {len(frozen)}"
    version = {r["paper_id"]: r for r in json.loads((META / "version_text_match_audit.json").read_text(encoding="utf-8"))["results"]}
    parser = Parser(RESOURCES)
    cache = Cache(parser)
    manifest, per_paper = [], []
    for row in sorted(frozen, key=lambda r: r["paper_id"]):
        pid = row["paper_id"]
        original_path = ROOT / "data/papers/original" / pid / "mineru/Original.md"
        original_bytes = original_path.read_bytes()
        assert sha_bytes(original_bytes) == row["original_markdown_sha256"], f"{pid}: Original SHA mismatch"
        run_dir = RUN_ROOT / pid / "run"
        fin = json.loads((run_dir / "finalization.json").read_text(encoding="utf-8"))
        final_bytes = (run_dir / "simplified.final.md").read_bytes()
        assert fin["status"] == "REVIEW_COMPLETE", pid
        assert fin["human_review_complete"] is True and fin["unreviewed_count"] == 0, pid
        assert fin["all_candidates_processed"] is True, pid
        assert fin["source_sha256"] == sha_bytes(original_bytes), f"{pid}: finalization source SHA mismatch"
        assert fin["output_sha256"] == sha_bytes(final_bytes), f"{pid}: simplified.final.md SHA mismatch"
        with (run_dir / "human_review.csv").open(encoding="utf-8", newline="") as stream:
            review = list(csv.DictReader(stream))
        accepts = [r for r in review if r["decision"] == "ACCEPT"]
        assert len(accepts) == fin["accepted_changes"], f"{pid}: accepted count mismatch"
        effective = [r for r in accepts if r["proposed_text"] != r["original"]]
        out_dir = ROOT / "data/papers/simplified" / pid
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "Simplified.md").write_bytes(final_bytes)
        (out_dir / "finalization.json").write_bytes((run_dir / "finalization.json").read_bytes())
        assert sha_bytes((out_dir / "Simplified.md").read_bytes()) == fin["output_sha256"], pid
        cov = version[pid]["5gram_release_coverage"]
        tier = "high_ge_70" if cov >= 0.70 else "medium_50_to_70" if cov >= 0.50 else "low_lt_50"
        manifest.append({
            "paper_id": pid, "title": row["title"],
            "original_path": f"data/papers/original/{pid}/mineru/Original.md", "original_sha256": sha_bytes(original_bytes),
            "simplified_path": f"data/papers/simplified/{pid}/Simplified.md", "simplified_sha256": fin["output_sha256"],
            "finalization_status": fin["status"], "day5_reviewer_type": "AI-agent_not_human_gold",
            "accepted_changes": fin["accepted_changes"], "noop_accepted": len(accepts) - len(effective),
            "effective_changes": len(effective), "rejected_changes": sum(r["decision"] == "REJECT" for r in review),
            "candidate_count": len(review), "annotated_weakness_count": int(row["annotated_weakness_count"]),
            "five_gram_release_coverage": cov, "version_overlap_tier": tier,
            "submission_version_status": row["submission_version_status"],
            "paper_version_matches_review": row["paper_version_matches_review"],
            "cross_validation_5": pid in CROSS_VALIDATION_5, "day8_pilot_3": pid in DAY8_PILOT_3})
        o_text, s_text = original_bytes.decode("utf-8"), final_bytes.decode("utf-8")
        o_paras = [b["text"] for b in paragraphs(o_text)[0]]
        s_paras = [b["text"] for b in paragraphs(s_text)[0]]
        o_set, s_set = set(o_paras), set(s_paras)
        o_mod = [t for t in o_paras if t not in s_set]
        s_mod = [t for t in s_paras if t not in o_set]
        full_o, full_s = summarize(o_paras, cache), summarize(s_paras, cache)
        mod_o, mod_s = summarize(o_mod, cache), summarize(s_mod, cache)
        full_o["char_count"], full_s["char_count"] = len(o_text), len(s_text)
        per_paper.append({"paper_id": pid, "version_overlap_tier": tier,
                          "effective_changes": len(effective),
                          "full_document": delta(full_o, full_s), "modified_paragraphs_only": delta(mod_o, mod_s),
                          "char_count": {"original": len(o_text), "simplified": len(s_text)}})
        print(f"{pid}: ok  eff={len(effective)} parsed_unique_paragraphs={cache.parsed} elapsed={time.perf_counter()-started:.0f}s", flush=True)

    def aggregate(scope, subset=None):
        rows = [p for p in per_paper if subset is None or p["paper_id"] in subset]
        out = {"n_papers": len(rows)}
        for m in METRICS:
            o = [p[scope][m]["original"] for p in rows]
            s = [p[scope][m]["simplified"] for p in rows]
            d = [p[scope][m]["delta"] for p in rows]
            pct = [p[scope][m]["pct_change"] for p in rows if p[scope][m]["pct_change"] is not None]
            out[m] = {"mean_original": statistics.fmean(o), "mean_simplified": statistics.fmean(s),
                      "mean_delta": statistics.fmean(d), "median_delta": statistics.median(d),
                      "mean_pct_change": statistics.fmean(pct) if pct else None,
                      "median_pct_change": statistics.median(pct) if pct else None,
                      "min_pct_change": min(pct) if pct else None, "max_pct_change": max(pct) if pct else None}
        return out

    high = {m["paper_id"] for m in manifest if m["version_overlap_tier"] == "high_ge_70"}
    ge50 = {m["paper_id"] for m in manifest if m["version_overlap_tier"] != "low_lt_50"}
    summary = {scope: {"all_17": aggregate(scope), "overlap_ge_50": aggregate(scope, ge50),
                       "overlap_ge_70": aggregate(scope, high)} for scope in ("full_document", "modified_paragraphs_only")}
    generated = datetime.now(timezone.utc).isoformat()
    (META / "paired_corpus_manifest.json").write_text(json.dumps(
        {"generated_at": generated, "n_papers": len(manifest),
         "note": "Simplified texts are Day 5 REVIEW_COMPLETE finals reviewed by AI agents (not human expert gold). "
                 "Version correspondence with reviewed submissions remains unverified for all papers.",
         "papers": manifest}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    audit = {"generated_at": generated, "parser": parser.info, "elapsed_seconds": time.perf_counter() - started,
             "unique_paragraphs_parsed": cache.parsed, "stanza_parse_seconds": cache.parse_seconds,
             "metric_definitions": {
                 "scope.full_document": "all applicable narrative paragraphs extracted by markdown_source.paragraphs from the full Markdown file",
                 "scope.modified_paragraphs_only": "O paragraphs whose exact text is absent from S, vs S paragraphs whose exact text is absent from O (set difference on paragraph text)",
                 "mean_sentence_words": "mean over Stanza sentences of non-PUNCT/SYM word count (nlp.syntax word_count)",
                 "mean_clauses_per_sentence": "mean of nlp.syntax clause_count_approx (1 + distinct clause-like predicates); heuristic, not gold",
                 "mean_dependency_depth": "mean over sentences of max root-path length (nlp.syntax dependency_depth; root word counted as 1)",
                 "p90/max_dependency_depth": "nearest-rank 90th percentile / maximum of per-sentence depth",
                 "pct_change": "100*(S-O)/O; null when O is 0"},
             "caveat": "Sentence length drop alone does not prove syntactic or argumentative complexity dropped proportionally. "
                       "Stanza sentence segmentation of S may differ from Day 4 splitting boundaries.",
             "summary": summary, "per_paper": per_paper}
    (META / "syntactic_dose_audit.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    write_report(audit, manifest)
    print("done", f"{time.perf_counter()-started:.0f}s")


def fmt(v, digits=2):
    return "n/a" if v is None else f"{v:.{digits}f}"


def write_report(audit, manifest):
    lines = ["# Day 6 句法剂量审计（Original vs. Simplified，17 篇）", "",
             f"生成时间：{audit['generated_at']}。Stanza {audit['parser']['stanza_version']}（CPU），指标定义见 `syntactic_dose_audit.json`。", "",
             "> 注意：句长下降本身不能证明句法复杂度或论证复杂度按同等比例下降；Simplified 为 Day 5 AI 审查代理核验的定稿，非人类专家 gold；论文版本与评审投稿版本仍未验证。", ""]
    for scope, title in (("full_document", "全文级（所有适用叙述段落）"), ("modified_paragraphs_only", "仅被修改段落")):
        lines += [f"## {title}", "", "| 子集 | 论文数 | 平均句长 O→S (词) | 每句分句数 O→S | 平均依存深度 O→S | 句长变化 % (均值/中位) | 深度变化 % (均值/中位) |", "| --- | ---: | --- | --- | --- | --- | --- |"]
        for key, label in (("all_17", "全部 17 篇"), ("overlap_ge_50", "5-gram ≥ 50%"), ("overlap_ge_70", "5-gram ≥ 70%")):
            a = audit["summary"][scope][key]
            w, c, d = a["mean_sentence_words"], a["mean_clauses_per_sentence"], a["mean_dependency_depth"]
            lines.append(f"| {label} | {a['n_papers']} | {fmt(w['mean_original'])}→{fmt(w['mean_simplified'])} | {fmt(c['mean_original'])}→{fmt(c['mean_simplified'])} | {fmt(d['mean_original'])}→{fmt(d['mean_simplified'])} | {fmt(w['mean_pct_change'])}/{fmt(w['median_pct_change'])} | {fmt(d['mean_pct_change'])}/{fmt(d['median_pct_change'])} |")
        lines.append("")
    lines += ["## 逐篇（全文级）", "", "| 论文 | 版本重合档 | 有效替换 | 句数 O→S | 平均句长 O→S | 句长 % | 每句分句 O→S | 深度 O→S | 深度 % | 字符 O→S |", "| --- | --- | ---: | --- | --- | ---: | --- | --- | ---: | --- |"]
    for p in audit["per_paper"]:
        f = p["full_document"]
        lines.append(f"| {p['paper_id']} | {p['version_overlap_tier']} | {p['effective_changes']} | {f['sentence_count']['original']}→{f['sentence_count']['simplified']} | {fmt(f['mean_sentence_words']['original'])}→{fmt(f['mean_sentence_words']['simplified'])} | {fmt(f['mean_sentence_words']['pct_change'])} | {fmt(f['mean_clauses_per_sentence']['original'])}→{fmt(f['mean_clauses_per_sentence']['simplified'])} | {fmt(f['mean_dependency_depth']['original'])}→{fmt(f['mean_dependency_depth']['simplified'])} | {fmt(f['mean_dependency_depth']['pct_change'])} | {p['char_count']['original']}→{p['char_count']['simplified']} |")
    lines += ["", "## 对 P1 #6（低剂量零效应风险）的判断", "", "见下方随运行结果补充的数值解读；若全文级平均依存深度下降仅为个位数百分比，则 O 与 S 差异很弱时不得直接宣布“LLM 对句法鲁棒”，需先做高剂量压力测试。", ""]
    (META / "syntactic_dose_report.md").write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    main()
