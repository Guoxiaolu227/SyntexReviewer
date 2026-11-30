#!/usr/bin/env python3
"""Audit and file-freeze verified MinerU copies while keeping revision uncertainty separate."""
from __future__ import annotations
import argparse,csv,hashlib,json,re,datetime
from pathlib import Path
import fitz

def sha(p):
 h=hashlib.sha256()
 with p.open("rb") as f:
  for b in iter(lambda:f.read(1<<20),b""):h.update(b)
 return h.hexdigest()
def main():
 ap=argparse.ArgumentParser();ap.add_argument("--project-root",type=Path,default=Path(__file__).resolve().parents[1]);a=ap.parse_args();root=a.project_root;cp=root/"data/metadata/papers.csv"
 rows=list(csv.DictReader(cp.open(encoding="utf-8-sig",newline="")));checks=[]
 for row in rows:
  pid=row["paper_id"];d=root/"data/papers/original"/pid;pdf=d/"source.pdf";md=d/"mineru/full.md";manifest=d/"mineru/mineru-manifest.json";item={"paper_id":pid,"pdf_exists":pdf.exists(),"markdown_exists":md.exists(),"manifest_exists":manifest.exists(),"freeze_status":"not_frozen"}
  if pdf.exists():item["pdf_sha256"]=sha(pdf);item["pdf_hash_matches_record"]=item["pdf_sha256"]==row.get("pdf_sha256")
  if pdf.exists():
   with fitz.open(pdf) as document:row["pdf_page_count"]=len(document)
  if manifest.exists():
   try:item["mineru_manifest"]=json.loads(manifest.read_text(encoding="utf-8"))
   except Exception as e:item["manifest_error"]=str(e)
  qa_path=d/"extraction_qa.json"
  if qa_path.exists():
   try:
    qa=json.loads(qa_path.read_text(encoding="utf-8"));item["extraction_qa_status"]=qa.get("status");item["extraction_qa_missing_blocks"]=len(qa.get("missing_elements_from_markdown",[]));item["extraction_qa_missing_pages"]=len(qa.get("missing_pdf_pages",[]));item["extraction_qa_missing_images"]=len(qa.get("missing_local_images",[]))
   except Exception as e:item["extraction_qa_error"]=str(e)
  if md.exists():
   text=md.read_text(encoding="utf-8",errors="replace");item.update({"mineru_markdown_sha256":sha(md),"markdown_chars":len(text),"markdown_words":len(re.findall(r"\b[\w'-]+\b",text)),"heading_count":len(re.findall(r"(?m)^#{1,6}\s+",text)),"paragraph_count":len([p for p in re.split(r"\n\s*\n",text) if p.strip()]),"table_marker_count":len(re.findall(r"(?m)^\s*\|.*\|\s*$",text)),"html_table_count":text.lower().count("<table"),"equation_marker_count":len(re.findall(r"\$\$|\\\[|\\\(|\\begin\{(?:equation|align|gather)",text)),"citation_anchor_count":len(re.findall(r"\\cite[pt]?\s*\{|\[\d+(?:[\s,;\-–]+\d+)*\]|\([A-Z][A-Za-z-]+(?:\s+et al\.)?,?\s+20\d\d",text))})
   # Keep the frozen copy beside MinerU's image assets so relative image links stay valid.
   frozen=d/"mineru/Original.md"
   if not frozen.exists():frozen.write_text(text,encoding="utf-8",newline="\n")
   item["original_markdown"]=str(frozen.relative_to(root)).replace("\\","/");item["original_markdown_sha256"]=sha(frozen);item["original_copy_matches_mineru"]=sha(frozen)==sha(md)
   row["original_markdown"]=item["original_markdown"];row["original_markdown_sha256"]=item["original_markdown_sha256"]
   row["mineru_status"]="parsed_candidate";row["markdown_sha256"]=item["original_markdown_sha256"]
  elif pdf.exists():row["mineru_status"]="pending_parse"
  manifest=item.get("mineru_manifest") or {}
  file_gate=bool(pdf.exists() and md.exists() and item.get("pdf_hash_matches_record") and item.get("markdown_chars",0)>1000 and item.get("original_copy_matches_mineru") and manifest.get("model_version")=="vlm" and manifest.get("enable_formula") is True and manifest.get("enable_table") is True and row.get("visual_audit_status")=="source_pdf_sampled_2_pages" and item.get("extraction_qa_status")=="passed_automated_integrity" and item.get("extraction_qa_missing_blocks")==0 and item.get("extraction_qa_missing_pages")==0 and item.get("extraction_qa_missing_images")==0)
  item["file_freeze_gate_passed"]=file_gate;item["version_match_status"]=row.get("paper_version_matches_review","unverified")
  if file_gate:item["freeze_status"]="frozen";row["freeze_status"]="frozen";row["original_file_status"]="frozen";row["content_screen_status"]="automated_structure_pass; manual semantic/page comparison pending"
  else:item["freeze_status"]="not_frozen";row["freeze_status"]="not_frozen";row["original_file_status"]="not_frozen"
  item["version_status"]=row.get("submission_version_status");item["visual_audit_status"]=row.get("visual_audit_status","not_manually_audited");item["content_screen_status"]=row.get("content_screen_status","not_manually_screened");checks.append(item)
 fields=list(rows[0].keys()) if rows else []
 for col in ["markdown_sha256","original_markdown_sha256","pdf_page_count","visual_audit_status","content_screen_status","freeze_status","original_file_status"]:
  if col not in fields:fields.append(col)
 with cp.open("w",encoding="utf-8-sig",newline="") as f:w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(rows)
 dest=root/"data/metadata/original_markdown_audit.json";dest.write_text(json.dumps({"audited_at":datetime.datetime.now(datetime.timezone.utc).isoformat(),"freeze_policy":"Freeze is file-level: a local Original.md with verified PDF/Markdown hashes, MinerU vlm formula/table output, structural checks, and representative PDF visual samples can be frozen as the experimental input even if its OpenReview revision match remains unverified. Revision and page-by-page comparison risks stay separate and visible.","visual_inspection":"source PDF representative pages were inspected; full-page comparison against MinerU Markdown is not complete.","results":checks},ensure_ascii=False,indent=2),encoding="utf-8")
 print(json.dumps({"rows":len(checks),"pdfs":sum(x["pdf_exists"] for x in checks),"markdowns":sum(x["markdown_exists"] for x in checks),"frozen":sum(x["freeze_status"]=="frozen" for x in checks),"audit":str(dest),"results":[{"id":x["paper_id"],"md":x["markdown_exists"],"chars":x.get("markdown_chars"),"headings":x.get("heading_count"),"tables":x.get("table_marker_count",0)+x.get("html_table_count",0),"eqns":x.get("equation_marker_count"),"version":x["version_status"],"freeze":x["freeze_status"]} for x in checks]},ensure_ascii=False,indent=2))
if __name__=="__main__":main()
