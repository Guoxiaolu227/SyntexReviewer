#!/usr/bin/env python3
"""Resume selected CLAIMCHECK MinerU parses using MINERU_API_KEY from the environment."""
from __future__ import annotations
import argparse,csv,hashlib,importlib.util,json,os,sys,tempfile
from pathlib import Path

def sha256(p:Path)->str:
 h=hashlib.sha256()
 with p.open("rb") as f:
  for b in iter(lambda:f.read(1<<20),b""):h.update(b)
 return h.hexdigest()

def main()->int:
 ap=argparse.ArgumentParser()
 ap.add_argument("--project-root",type=Path,default=Path(__file__).resolve().parents[1])
 ap.add_argument("--parser",type=Path,default=Path(r"D:\NJUST\读文献\tools\mineru_parse.py"))
 ap.add_argument("--paper-id",nargs="*",default=None)
 ap.add_argument("--model",choices=["vlm","pipeline"],default="vlm")
 ap.add_argument("--timeout",type=int,default=1800)
 ap.add_argument("--force",action="store_true",help="reparse even if a MinerU full.md already exists (replaces that MinerU output folder)")
 ap.add_argument("--dry-run",action="store_true",help="list pending papers without calling MinerU")
 a=ap.parse_args();root=a.project_root.resolve();rows=list(csv.DictReader((root/"data/metadata/papers.csv").open(encoding="utf-8-sig",newline="")));wanted=set(a.paper_id or [])
 if a.paper_id and not wanted.issubset({r["paper_id"] for r in rows}):raise SystemExit("unknown Paper ID in --paper-id")
 jobs=[]
 for r in rows:
  pid=r["paper_id"]
  if wanted and pid not in wanted:continue
  if not r.get("pdf_sha256"):continue
  pdf=root/"data/papers/original"/pid/"source.pdf";out=root/"data/papers/original"/pid/"mineru"
  if not pdf.is_file():raise SystemExit(f"missing PDF for {pid}: {pdf}")
  if sha256(pdf)!=r["pdf_sha256"]:raise SystemExit(f"PDF hash mismatch for {pid}; refresh papers.csv before parsing")
  if not a.force and (out/"full.md").is_file():continue
  jobs.append({"pdf":str(pdf),"slug":pid,"output":str(out)})
 print(json.dumps({"selected_jobs":len(jobs),"paper_ids":[j["slug"] for j in jobs],"model":a.model,"dry_run":a.dry_run},ensure_ascii=False))
 if a.dry_run or not jobs:return 0
 token=os.environ.get("MINERU_API_KEY")
 if not token:raise SystemExit("MINERU_API_KEY is not set")
 if not a.parser.is_file():raise SystemExit(f"MinerU parser not found: {a.parser}; pass --parser")
 fd,path=tempfile.mkstemp(prefix="syntexreview-mineru-jobs-",suffix=".json")
 try:
  with os.fdopen(fd,"w",encoding="utf-8") as f:json.dump(jobs,f,ensure_ascii=False)
  spec=importlib.util.spec_from_file_location("syntexreview_mineru_parser",a.parser);mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
  mod.read_token=lambda _unused:token
  sys.argv=[str(a.parser),"--jobs",path,"--model",a.model,"--lang","en","--timeout",str(a.timeout)]
  return int(mod.main() or 0)
 finally:
  try:os.unlink(path)
  except OSError:pass
if __name__=="__main__":raise SystemExit(main())
