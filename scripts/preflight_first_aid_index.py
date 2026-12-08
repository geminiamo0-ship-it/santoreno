#!/usr/bin/env python3
"""Validate the supplied First Aid corpus in runner-local storage; report aggregates only."""
import collections, hashlib, io, json, os, pathlib, re, sys, zipfile
import tiktoken

source=pathlib.Path(os.environ["SOURCE_ARCHIVE"])
out=pathlib.Path(os.environ["REPORT_DIR"])
out.mkdir(exist_ok=True,parents=True)
root="first_aid_output_full_v3_6/"
def brief(x):
    if isinstance(x,list):
        return {"type":"list","count":len(x),"record_keys":sorted(x[0]) if x and isinstance(x[0],dict) else []}
    if isinstance(x,dict):
        return {"type":"dict","keys":sorted(x),"list_counts":{k:len(v) for k,v in x.items() if isinstance(v,list)},"record_keys":{k:sorted(v[0]) for k,v in x.items() if isinstance(v,list) and v and isinstance(v[0],dict)}}
    return {"type":type(x).__name__}
with zipfile.ZipFile(source) as z:
    files=[i for i in z.infolist() if not i.is_dir()]
    names=[i.filename for i in files]
    if len(names)!=len(set(names)):
        sys.exit("Duplicate ZIP member paths")
    if any(not n.startswith(root) or ".." in pathlib.PurePosixPath(n).parts or "\\" in n for n in names):
        sys.exit("Unexpected path layout")
    index=[i for i in files if i.filename.startswith(root+"search/") and i.filename.endswith(".md")]
    ids=[pathlib.PurePosixPath(i.filename).stem for i in index]
    if len(ids)!=len(set(ids)) or any(not re.fullmatch(r"fa2026_chunk_[a-f0-9]+",i) for i in ids):
        sys.exit("Invalid index IDs")
    enc=tiktoken.get_encoding("cl100k_base")
    sizes=[]
    for i in index:
        s=z.read(i).decode("utf-8")
        if not s.strip():
            sys.exit("Empty Markdown")
        sizes.append(len(enc.encode(s,disallowed_special=())))
    print("Verified",len(index),"nonempty UTF-8 Markdown documents")
    folders=collections.Counter()
    folder_bytes=collections.Counter()
    for i in files:
        relative=i.filename[len(root):]
        group=relative.split("/")[0] if "/" in relative else "(root)"
        folders[group]+=1
        folder_bytes[group]+=i.file_size
    manifests={}
    index_records=None
    for i in files:
        if i.filename.startswith(root+"manifests/") and i.filename.endswith(".json"):
            obj=json.loads(z.read(i))
            manifests[pathlib.PurePosixPath(i.filename).name]=brief(obj)
            if i.filename.endswith("/indexing_manifest.json"):
                if isinstance(obj,list):
                    index_records=obj
                elif isinstance(obj,dict):
                    candidates=[v for k,v in obj.items() if isinstance(v,list) and v and isinstance(v[0],dict)]
                    if len(candidates)==1:
                        index_records=candidates[0]
    report_fields={}
    for basename in ["token_cost_report.json","indexing_integrity.json","chunk_reconciliation.json"]:
        p=root+"reports/"+basename
        if p in names:
            o=json.loads(z.read(p))
            report_fields[basename]={k:v for k,v in o.items() if isinstance(v,(int,float,bool)) or k in ("status","tokenizer_method","counts") and isinstance(v,(str,dict))}
            report_fields[basename]["list_counts"]={k:len(v) for k,v in o.items() if isinstance(v,list)}
    manifest_ids=[]
    if index_records:
        for rec in index_records:
            if not isinstance(rec,dict): continue
            for k in ("chunk_id","id","document_id","file_path","path","filename","file"):
                val=rec.get(k)
                if isinstance(val,str):
                    m=re.search(r"fa2026_chunk_[a-f0-9]+",val)
                    if m:
                        manifest_ids.append(m.group())
                        break
    inner=[]
    for i in files:
        if i.filename.endswith(".zip"):
            # List nested archive structure in memory without extracting or publishing it.
            if i.file_size>800_000_000:
                inner.append({"name":pathlib.PurePosixPath(i.filename).name,"inspection":"skipped oversized nested ZIP"})
                continue
            with zipfile.ZipFile(io.BytesIO(z.read(i))) as zz:
                entries=[j for j in zz.infolist() if not j.is_dir()]
                inner.append({"name":pathlib.PurePosixPath(i.filename).name,"entries":len(entries),"extensions":dict(collections.Counter(pathlib.PurePosixPath(j.filename).suffix.lower() for j in entries))})
    cost=report_fields.get("token_cost_report.json",{})
    integrity=report_fields.get("indexing_integrity.json",{})
    report={"archive_size":source.stat().st_size,"markdown_count":len(index),"markdown_bytes":sum(i.file_size for i in index),"actual_cl100k_base_tokens":sum(sizes),"max_cl100k_base_tokens":max(sizes),"docs_over_1024":sum(n>1024 for n in sizes),"docs_over_2048":sum(n>2048 for n in sizes),"docs_over_4096":sum(n>4096 for n in sizes),"manifest_record_count":len(index_records) if index_records is not None else None,"manifest_ids_detected":len(manifest_ids),"manifest_missing_ids":len(set(ids)-set(manifest_ids)) if manifest_ids else None,"manifest_extra_ids":len(set(manifest_ids)-set(ids)) if manifest_ids else None,"archive_report_doc_count_matches":cost.get("documents_count")==len(index),"folders":dict(folders),"folder_bytes":dict(folder_bytes),"manifest_schemas":manifests,"report_fields":report_fields,"nested_archives":inner,"previous_report_docs":2604,"difference_vs_previous":len(index)-2604,"medical_accuracy_verified":integrity.get("medical_accuracy_verified",False)}
    (out/"preflight.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
    print(json.dumps(report,indent=2))
    if not report["archive_report_doc_count_matches"]:
        sys.exit("Archive's own token report does not match Markdown files")
    if not manifest_ids or len(set(manifest_ids))!=len(index) or len(manifest_ids)!=len(index) or set(manifest_ids)!=set(ids):
        sys.exit("Index manifest IDs cannot be reconciled automatically")
print("Structural index preflight passed; clinical accuracy and revision selection remain separate.")
