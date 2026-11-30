#!/usr/bin/env python3
"""Retrieve openly available author versions for the seeded CLAIMCHECK sample."""
from __future__ import annotations
import argparse, concurrent.futures, csv, hashlib, json, re, time
from pathlib import Path
import requests
# IDs below were matched against source titles on official arXiv records. A public preprint is not presumed identical to a reviewed submission.
SOURCES={
 "URI2aAQiQC":("arxiv","2308.15122"), "ZJZqO4grws":("arxiv","2410.05975v1"), "sxZlp9ZoHD":("arxiv","2307.08621v1"),
 "VD3lb3XWqa":("author_preprint","https://www.cameronwitkowski.com/wp-content/uploads/2024/05/Turing_Test_SA_preprint_final.pdf"),
 "YZoGmJrOS9":("arxiv","2411.03945"), "ZHMYXfk4b1":("arxiv","2309.02848"),
 "a648X9AoL4":("arxiv","2305.08291"), "biaOpY5gAo":("arxiv","2307.05695"),
 "cx8lw7WXY4":("arxiv","2309.14872"), "h8goI8uPXM":("arxiv","2404.12759"),
 "kJHKkRAZ0W":("arxiv","2306.04099"), "qNYYb4nOKA":("arxiv","2404.04068"),
 "rcch4UsMBi":("arxiv","2402.13064"), "uNZpvFlsg9":("arxiv","2402.01830"),
 "uS9RZH6K65":("arxiv","2404.14890"), "uvvVjWP1aj":("arxiv","2406.07358"),
 "vYmvgxpgwH":("arxiv","2408.00724"), "wH36UKML4x":("arxiv","2410.05345"),
}
def digest(p):
 h=hashlib.sha256()
 with p.open("rb") as f:
  for chunk in iter(lambda:f.read(1<<20),b""): h.update(chunk)
 return h.hexdigest()
def get(source):
 kind,value=source
 return f"https://arxiv.org/pdf/{value}" if kind=="arxiv" else value
def dl(row,root):
 import fitz
 url=get(SOURCES[row["paper_id"]]);dest=root/row["paper_id"]/"source.pdf";dest.parent.mkdir(parents=True,exist_ok=True)
 try:
  r=requests.get(url,timeout=90,headers={"User-Agent":"SyntexReview/0.1; open research pilot"});r.raise_for_status()
  if not r.content.startswith(b"%PDF-"): raise ValueError(f"non-PDF response ({r.status_code}, {r.headers.get('Content-Type')})")
  dest.write_bytes(r.content);doc=fitz.open(dest); pages=len(doc); text="\n".join(page.get_text() for page in doc);doc.close()
  if pages>200: raise ValueError(f"{pages} pages exceeds MinerU limit")
  if len(text.strip())<1000: raise ValueError("PDF text layer too short; requires OCR/visual assessment")
  typ,ident=SOURCES[row["paper_id"]]
  return {"paper_id":row["paper_id"],"ok":True,"url":url,"source_type":typ,"persistent_id":ident,"path":str(dest),"sha256":digest(dest),"bytes":len(r.content),"pages":pages,"pdf_text_chars":len(text),"first_page_text":re.sub(r"\s+"," ",text[:180]).strip()}
 except Exception as e:return {"paper_id":row["paper_id"],"ok":False,"url":url,"error":type(e).__name__+": "+str(e)[:250]}
def main():
 ap=argparse.ArgumentParser();ap.add_argument("--project-root",type=Path,default=Path(__file__).resolve().parents[1]);ap.add_argument("--workers",type=int,default=4);a=ap.parse_args()
 csvp=a.project_root/"data/metadata/papers.csv";rows=list(csv.DictReader(csvp.open(encoding="utf-8-sig",newline="")))
 for r in rows:
  r.setdefault("manuscript_source_identifier","")
  source=SOURCES.get(r["paper_id"])
  if source and r.get("pdf_sha256"):
   r["pdf_source_type"]=source[0];r["manuscript_source_identifier"]=source[1]
 available=[r for r in rows if r["paper_id"] in SOURCES and not (r.get("pdf_sha256") and (a.project_root/"data/papers/original"/r["paper_id"]/"source.pdf").is_file())]
 with concurrent.futures.ThreadPoolExecutor(max_workers=a.workers) as ex: results=list(ex.map(lambda r:dl(r,a.project_root/"data/papers/original"),available))
 by={r["paper_id"]:r for r in rows}
 for z in results:
  row=by[z["paper_id"]]
  if z["ok"]:
   row["pdf_source_url"]=z["url"];row["pdf_source_type"]=z["source_type"];row["manuscript_source_identifier"]=z["persistent_id"];row["pdf_sha256"]=z["sha256"];row["mineru_status"]="pdf_downloaded_pending_revision_audit";row["submission_version_status"]="public_preprint_or_author_pdf_revision_unverified";row["paper_version_matches_review"]="unverified_until_text_and_revision_audit"
   row["screening_notes"] = (row["screening_notes"] + f" Public full text retrieved: {z['url']} ({z['pages']} pp; sha256 {z['sha256']}); OpenReview original/revision cross-check pending.").strip()
  else:row["screening_notes"]+=f" PDF retrieval failed: {z['error']}"
 with csvp.open("w",encoding="utf-8-sig",newline="") as f:
  w=csv.DictWriter(f,fieldnames=rows[0].keys());w.writeheader();w.writerows(rows)
 out=a.project_root/"data/metadata/pdf_retrieval_audit.json";out.write_text(json.dumps({"retrieved_at":time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime()),"source_policy":"official arXiv PDFs for title-matched author preprints; author URL otherwise; no claim of OpenReview revision identity","results":results},ensure_ascii=False,indent=2),encoding="utf-8")
 print(json.dumps({"retrieved":sum(x["ok"] for x in results),"failed":sum(not x["ok"] for x in results),"audit":str(out),"results":results},ensure_ascii=False,indent=2))
if __name__=="__main__":main()
