#!/usr/bin/env python3
"""Reproducibly select CLAIMCHECK main papers/reviews and export traceable source rows."""
from __future__ import annotations
import argparse, csv, hashlib, json, random, re
from pathlib import Path

def sha256(p: Path) -> str:
    h=hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda:f.read(1024*1024),b""): h.update(b)
    return h.hexdigest()


def raw_span_offsets(review: str, normalized_start: int, normalized_span: str):
    """Map a normalized match back to unchanged review characters."""
    positions = []
    previous_end = 0
    for match in re.finditer(r"\S+", review):
        if positions:
            positions.append(previous_end)
        positions.extend(range(match.start(), match.end()))
        previous_end = match.end()
    if normalized_start < 0 or not normalized_span:
        raise ValueError("A released weakness span could not be aligned to its review")
    return positions[normalized_start], positions[normalized_start + len(normalized_span) - 1] + 1

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--dataset-root",type=Path,default=Path(r"D:\NJUST\读文献\datasets\CLAIMCHECK_repo\CLAIMCHECK-main"))
    ap.add_argument("--project-root",type=Path,default=Path(__file__).resolve().parents[1])
    ap.add_argument("--seed",type=int,default=20261127); ap.add_argument("--target",type=int,default=20)
    a=ap.parse_args(); source=a.dataset_root/"data/texts/source/main.json"
    raw=json.loads(source.read_text(encoding="utf-8")); groups={}
    for key,record in raw.items(): groups.setdefault(key[:-1],[]).append((key,record))
    prior_path=a.project_root/"data/metadata/papers.csv"
    prior={r.get("paper_id"):r for r in csv.DictReader(prior_path.open(encoding="utf-8-sig",newline=""))} if prior_path.exists() else {}
    candidates=[]
    for pid,records in groups.items():
        paper=records[0][1]["meta"]; text="\n".join(paper.get("text",[]))
        valid=[(k,v) for k,v in records if (v.get("response",{}).get("Weakness associated with claims") or [])]
        if valid and text.strip():
            candidates.append({"paper_id":pid,"title":paper.get("title", ""),"records":valid,"source_review_count":len(records),"text_chars":len(text),"source_paper_record":records[0][1]})
    rng=random.Random(a.seed)
    if a.target>len(candidates): raise SystemExit(f"target={a.target}, eligible={len(candidates)}")
    drawn_ids=[x["paper_id"] for x in rng.sample(candidates,a.target)]
    selection_file=a.project_root/"data/metadata/selected_paper_ids.json"
    selected_ids=json.loads(selection_file.read_text(encoding="utf-8"))["selected_paper_ids"] if selection_file.exists() else drawn_ids
    missing=set(selected_ids)-{x["paper_id"] for x in candidates}
    if missing: raise SystemExit(f"selected IDs absent from CLAIMCHECK main: {sorted(missing)}")
    if len(selected_ids)!=a.target: raise SystemExit(f"pinned selection has {len(selected_ids)} IDs, target={a.target}")
    selected=sorted([x for x in candidates if x["paper_id"] in set(selected_ids)],key=lambda x:x["paper_id"])
    reserve_rng=random.Random(a.seed+1)
    reserve_order=reserve_rng.sample([x for x in candidates if x["paper_id"] not in set(selected_ids)],sum(x["paper_id"] not in set(selected_ids) for x in candidates))
    ds_hash=sha256(source)
    papers=a.project_root/"data/metadata/papers.csv"; reviews=a.project_root/"data/reviews/reviews.jsonl"; reserve_path=a.project_root/"data/metadata/candidate_pool_reserve.csv"
    papers.parent.mkdir(parents=True,exist_ok=True);reviews.parent.mkdir(parents=True,exist_ok=True)
    with reserve_path.open("w",encoding="utf-8-sig",newline="") as f:
        cols=["reserve_rank","paper_id","title","main_review_count","eligible_annotated_review_count","annotated_weakness_count","paper_text_chars","dataset_split","dataset_source_sha256","selected_seed","markdown_sha256","pdf_page_count","visual_audit_status","content_screen_status","freeze_status"]
        w=csv.DictWriter(f,fieldnames=cols);w.writeheader()
        for rank,p in enumerate(reserve_order,1):
            w.writerow({"reserve_rank":rank,"paper_id":p["paper_id"],"title":p["title"],"main_review_count":p["source_review_count"],"eligible_annotated_review_count":len(p["records"]),"annotated_weakness_count":sum(len(v["response"].get("Weakness associated with claims",[])) for _,v in p["records"]),"paper_text_chars":p["text_chars"],"dataset_split":"main","dataset_source_sha256":ds_hash,"selected_seed":a.seed})
    fields=["paper_id","title","dataset_split","dataset_key","venue_year","review_id","review_count","eligible_annotated_review_count","annotated_weakness_count","paper_text_chars","pdf_source_url","pdf_source_type","submission_version_status","submission_forum_id","submission_note_id","submission_revision_id","submission_revision_date","manuscript_source_identifier","pdf_sha256","paper_version_matches_review","screening_status","screening_notes","original_markdown","mineru_status","freeze_status","dataset_source_file","dataset_source_sha256","selected_seed","markdown_sha256","pdf_page_count","visual_audit_status","content_screen_status"]
    for old in prior.values():
        for col in old:
            if col not in fields: fields.append(col)
    review_lines=[]
    with papers.open("w",encoding="utf-8-sig",newline="") as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader()
        for p in selected:
            key,record=rng.choice(p["records"]);meta=record["meta"]; anns=record.get("response",{}).get("Weakness associated with claims",[])
            weak=[]
            norm=re.sub(r"\s+"," ",meta.get("review", "")).strip()
            for ix,item in enumerate(anns):
                span=item.get("Weakness span", ""); ws=re.sub(r"\s+"," ",span).strip(); start=norm.find(ws) if ws else -1
                ann=item.get("Weakness Annotation") or {}
                weak.append({"weakness_id":f"{key}:w{ix+1}","span":span,"span_normalized":ws,"review_norm_start":start,"review_norm_end":start+len(ws) if start>=0 else -1,"target_claims":item.get("Target claims") or [],"confidence_grounding_1_to_5":item.get("Weakness confidence score"),"agreement_validity_1_to_5":ann.get("agreement"),"subjectivity_1_to_5":ann.get("subjectivity"),"types":ann.get("weakness_type") or {},"source_annotation_status":"released_claimcheck_main_not_reaudited"})
                raw_start,raw_end=raw_span_offsets(meta.get("review",""),start,ws)
                weak[-1].update({"review_raw_start":raw_start,"review_raw_end":raw_end,"offset_convention":"zero-based Unicode character offsets; end-exclusive"})
            review_lines.append({"paper_id":p["paper_id"],"title":p["title"],"dataset_split":"main","dataset_key":key,"review_id":record.get("meta",{}).get("review_id",key[-1]),"review_source":"CLAIMCHECK public main split; original released review field","review_scope":"released review excerpt; completeness not assumed","review_text":meta.get("review",""),"review_sha256":hashlib.sha256(meta.get("review","").encode()).hexdigest(),"weaknesses":weak,"weakness_annotations_n":len(weak),"atomicity":"released spans preserved; atomicity not independently verified","annotation_review_status":"not_reaudited","dataset_source_file":"data/texts/source/main.json","dataset_source_sha256":ds_hash})
            outrow={"paper_id":p["paper_id"],"title":p["title"],"dataset_split":"main","dataset_key":key,"venue_year":"NeurIPS 2023/2024 (paper-specific year pending external verification)","review_id":key[-1],"review_count":p["source_review_count"],"eligible_annotated_review_count":len(p["records"]),"annotated_weakness_count":len(anns),"paper_text_chars":p["text_chars"],"pdf_source_url":"","pdf_source_type":"pending_official_openreview_or_traced_author_arxiv","submission_version_status":"pending","submission_forum_id":"","submission_note_id":"","submission_revision_id":"","submission_revision_date":"","manuscript_source_identifier":"","pdf_sha256":"","paper_version_matches_review":"unverified","screening_status":"candidate_pending_fulltext_and_manual_content_screen","screening_notes":"Seeded main candidate with non-empty text and released weakness annotation; manual Method/Experiment/Claim and version screening pending.","original_markdown":f"data/papers/original/{p['paper_id']}/mineru/Original.md","mineru_status":"pending_pdf","freeze_status":"not_frozen","dataset_source_file":"data/texts/source/main.json","dataset_source_sha256":ds_hash,"selected_seed":a.seed}
            if p["paper_id"] in prior:
                for k,v in prior[p["paper_id"]].items():
                    if k in fields and v not in (None, ""): outrow[k]=v
            # The sampled review identity and annotation count must follow this run's deterministic choice.
            outrow.update({"dataset_split":"main","dataset_key":key,"review_id":key[-1],
                           "review_count":p["source_review_count"],"eligible_annotated_review_count":len(p["records"]),
                           "annotated_weakness_count":len(anns),"paper_text_chars":p["text_chars"],"selected_seed":a.seed})
            w.writerow(outrow)
    with reviews.open("w",encoding="utf-8",newline="\n") as f:
        for item in review_lines:f.write(json.dumps(item,ensure_ascii=False)+"\n")
    print(json.dumps({"papers":len(selected),"reviews":len(review_lines),"dataset_sha256":ds_hash,"selected_ids":[p["paper_id"] for p in selected],"papers_csv":str(papers),"reviews_jsonl":str(reviews),"candidate_pool_reserve":str(reserve_path),"reserve_count":len(reserve_order)},ensure_ascii=False,indent=2))
if __name__=="__main__":main()
