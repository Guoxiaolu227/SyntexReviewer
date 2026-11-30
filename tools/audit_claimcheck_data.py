#!/usr/bin/env python3
"""Check CLAIMCHECK export identity, review links, and weakness character offsets."""
from __future__ import annotations
import argparse,csv,hashlib,json,re,datetime
from pathlib import Path

def sha(p:Path)->str:
 h=hashlib.sha256()
 with p.open("rb") as f:
  for b in iter(lambda:f.read(1<<20),b""):h.update(b)
 return h.hexdigest()
def norm(s:str)->str:return re.sub(r"\s+"," ",s or "").strip()
def main():
 ap=argparse.ArgumentParser(description=__doc__);ap.add_argument("--project-root",type=Path,default=Path(__file__).resolve().parents[1]);a=ap.parse_args();root=a.project_root.resolve()
 rows=list(csv.DictReader((root/"data/metadata/papers.csv").open(encoding="utf-8-sig",newline="")));reviews=[json.loads(x) for x in (root/"data/reviews/reviews.jsonl").read_text(encoding="utf-8").splitlines()]
 paper_by_id={x["paper_id"]:x for x in rows};review_by_id={x["paper_id"]:x for x in reviews};errors=[];offsets=0;span_count=0
 if len(rows)!=len(paper_by_id):errors.append({"kind":"duplicate_paper_id"})
 if len(reviews)!=len(review_by_id):errors.append({"kind":"duplicate_review_paper_id"})
 if set(paper_by_id)!=set(review_by_id):errors.append({"kind":"paper_review_id_sets_differ","papers_without_review":sorted(set(paper_by_id)-set(review_by_id)),"reviews_without_paper":sorted(set(review_by_id)-set(paper_by_id))})
 for pid,paper in paper_by_id.items():
  review=review_by_id.get(pid)
  if not review:continue
  if paper["dataset_key"]!=review["dataset_key"]:errors.append({"kind":"dataset_key_mismatch","paper_id":pid,"papers_csv":paper["dataset_key"],"reviews_jsonl":review["dataset_key"]})
  if paper["title"]!=review["title"]:errors.append({"kind":"title_mismatch","paper_id":pid})
  if hashlib.sha256(review["review_text"].encode("utf-8")).hexdigest()!=review["review_sha256"]:errors.append({"kind":"review_sha256_mismatch","paper_id":pid})
  normalized=norm(review["review_text"])
  for weakness in review["weaknesses"]:
   span_count+=1;s=weakness["review_norm_start"];e=weakness["review_norm_end"];raws=weakness.get("review_raw_start");rawe=weakness.get("review_raw_end");span=weakness["span_normalized"]
   if s<0 or e<s or e>len(normalized) or normalized[s:e]!=span:errors.append({"kind":"normalized_offset_mismatch","paper_id":pid,"weakness_id":weakness["weakness_id"]});continue
   if raws is None or rawe is None or raws<0 or rawe<raws or norm(review["review_text"][raws:rawe])!=span:errors.append({"kind":"raw_offset_mismatch","paper_id":pid,"weakness_id":weakness["weakness_id"]})
   else:offsets+=1
 audit={"audited_at":datetime.datetime.now(datetime.timezone.utc).isoformat(),"papers":len(rows),"reviews":len(reviews),"unique_paper_ids":len(paper_by_id),"unique_review_paper_ids":len(review_by_id),"weakness_spans":span_count,"raw_and_normalized_offsets_validated":offsets,"dataset_source_sha256":rows[0]["dataset_source_sha256"] if rows else None,"selection_manifest":"data/metadata/selected_paper_ids.json","errors":errors,"status":"passed" if not errors else "failed"}
 out=root/"data/metadata/claimcheck_integrity_audit.json";out.write_text(json.dumps(audit,ensure_ascii=False,indent=2),encoding="utf-8");print(json.dumps(audit,ensure_ascii=False,indent=2));return 0 if not errors else 1
if __name__=="__main__":raise SystemExit(main())
