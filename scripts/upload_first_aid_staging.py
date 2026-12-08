#!/usr/bin/env python3
"""Upload SHA-pinned, owner-selected corpus to two exclusive private staging buckets."""
import collections, concurrent.futures, hashlib, json, mimetypes, os, pathlib, re, threading, time, zipfile
from urllib.parse import quote
import requests

ACCOUNT="00f798c44eedd58e5004a9fd606dfd5f"
SEARCH="santo-first-aid-2026-staging"
ASSETS="santo-first-aid-2026-assets-staging"
INSTANCE="first-aid-2026-staging"
ROOT="first_aid_output_full_v3_6/"
EXPECTED_HASH="0b71e411193ace6a3f3e3b0c7177bcdef95d1658dbec42dcad3b45d50cb97c3a"
assert os.environ.get("CLOUDFLARE_ACCOUNT_ID")==ACCOUNT, "Unexpected target account"
TOKEN=os.environ["CLOUDFLARE_API_TOKEN"]
assert TOKEN, "Missing existing Cloudflare API credentials"
BASE=f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}"
out=pathlib.Path(os.environ["REPORT_DIR"])
out.mkdir(parents=True,exist_ok=True)
lock=threading.Lock()
next_slot=0.0
local=threading.local()

def request(method,path,**kw):
    global next_slot
    if not hasattr(local,"session"):
        local.session=requests.Session()
        local.session.headers["Authorization"]="Bearer "+TOKEN
    for attempt in range(9):
        with lock:
            now=time.monotonic()
            slot=max(now,next_slot)
            next_slot=slot+0.34
        time.sleep(max(0,slot-now))
        try:
            r=local.session.request(method,BASE+path,timeout=(15,90),**kw)
        except requests.RequestException:
            if attempt==8: raise RuntimeError("Network retries exhausted") from None
            time.sleep(min(60,2**attempt));continue
        if r.status_code==429 or 500<=r.status_code<600:
            if attempt==8: raise RuntimeError(f"Cloudflare retry limit: {r.status_code}")
            try: delay=int(r.headers.get("Retry-After","0"))
            except ValueError: delay=0
            time.sleep(max(delay,min(60,2**attempt)));continue
        if not r.ok:
            raise RuntimeError(f"Cloudflare {method} failed: HTTP {r.status_code}")
        return r
    raise RuntimeError("Unexpected retry exhaustion")

def api(method,path,**kw):
    x=request(method,path,**kw).json()
    if not x.get("success"):raise RuntimeError(f"Cloudflare {method} reported failure")
    return x

def bucketpath(b):
    assert b in (SEARCH,ASSETS)
    return "/r2/buckets/"+b

def private(b):
    base=bucketpath(b)
    assert not api("GET",base+"/domains/managed")["result"]["enabled"], "Public R2 disabled check failed"
    d=api("GET",base+"/domains/custom")["result"]
    assert not (d.get("domains") if isinstance(d,dict) else d), "Custom domain must be absent"

def listing(b):
    path=bucketpath(b)+"/objects"
    found={};cursor=None
    while True:
        q={"per_page":1000}
        if cursor:q["cursor"]=cursor
        v=api("GET",path,params=q)
        for x in v["result"]:
            assert x["key"] not in found,"Duplicate listed key"
            found[x["key"]]=x
        info=v.get("result_info",{})
        if not info.get("is_truncated"):break
        new=info.get("cursor")
        assert new and new!=cursor,"Pagination cursor unavailable"
        cursor=new
    return found

def safe(k):
    return isinstance(k,str) and bool(k) and not k.startswith("/") and "\\" not in k and not any(x in ("",".","..") for x in k.split("/")) and not re.search(r"[\x00-\x1f]",k) and not "://" in k

def keypath(b,k):
    assert safe(k)
    return bucketpath(b)+"/objects/"+quote(k,safe="/")

def md5(data):return hashlib.md5(data,usedforsecurity=False).hexdigest()
def sha(data):return hashlib.sha256(data).hexdigest()
def etag(x):return str(x.get("etag","")).strip('"').lower()

def upload(b,entries):
    private(b)
    current=listing(b)
    expected=set(entries)
    assert set(current)<=expected,"Unexpected objects in staging-only bucket; refusing to overwrite"
    def put(item):
        key,(data,kind)=item
        if key in current:
            if current[key].get("size")==len(data) and etag(current[key])==md5(data):return "skipped"
            old=request("GET",keypath(b,key)).content
            if sha(old)==sha(data):return "skipped"
            raise RuntimeError("Existing object differs; refusing overwrite")
        request("PUT",keypath(b,key),data=data,headers={"Content-Type":kind})
        return "uploaded"
    counts=collections.Counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        for i,status in enumerate(pool.map(put,entries.items()),1):
            counts[status]+=1
            if i%200==0 or i==len(entries):print(f"{b}: {i}/{len(entries)} processed",flush=True)
    final=listing(b)
    assert set(final)==expected,"R2 key coverage mismatch"
    fallback=0
    for k,(data,_) in entries.items():
        meta=final[k]
        assert meta["size"]==len(data),"R2 size mismatch"
        if etag(meta)!=md5(data):
            assert sha(request("GET",keypath(b,k)).content)==sha(data),"R2 readback hash mismatch"
            fallback+=1
    # Independently read back a deterministic sample using SHA-256.
    keys=sorted(entries)
    for k in {keys[0],keys[len(keys)//2],keys[-1]}:
        assert sha(request("GET",keypath(b,k)).content)==sha(entries[k][0]),"Sample readback mismatch"
    private(b)
    return {"bucket":b,"verified_count":len(final),"bytes":sum(len(v[0]) for v in entries.values()),"uploaded":counts["uploaded"],"already_verified":counts["skipped"],"full_readback_fallbacks":fallback,"public_access":False}

def make_index():
    items=api("GET","/ai-search/instances")["result"]
    prior=[x for x in items if x.get("id")==INSTANCE]
    if prior:
        assert prior[0].get("source")==SEARCH and prior[0].get("chunk_size")==4096,"Existing instance config differs"
        return {"instance":INSTANCE,"created":False}
    service=os.environ.get("AI_SEARCH_R2_SERVICE_TOKEN_ID","")
    if not service:
        return {"instance":INSTANCE,"created":False,"pending_reason":"Repository AI Search service-token ID unavailable"}
    assert re.fullmatch(r"[a-fA-F0-9-]{36}",service),"Invalid service token ID format"
    body={"id":INSTANCE,"type":"r2","source":SEARCH,"token_id":service,"embedding_model":"@cf/qwen/qwen3-embedding-0.6b","chunk":True,"chunk_size":4096,"chunk_overlap":0,"index_method":{"vector":True,"keyword":True},"indexing_options":{"use_ocr":False,"file_summary":False},"public_endpoint_params":{"enabled":False},"cache":False,"rewrite_query":False,"reranking":False,"max_num_results":10}
    api("POST","/ai-search/instances",json=body)
    return {"instance":INSTANCE,"created":True,"indexing_completion":"not yet verified"}

def load(z,p):return json.loads(z.read(ROOT+p))
def add(target,k,data,kind):
    assert safe(k),"Unsafe object key"
    assert k not in target,"Duplicate destination object key"
    target[k]=(data,kind)

source=pathlib.Path(os.environ["SOURCE_ARCHIVE"])
assert source.stat().st_size==707453560
with source.open("rb") as f:assert hashlib.file_digest(f,"sha256").hexdigest()==EXPECTED_HASH
report={"source_sha256":EXPECTED_HASH,"medical_accuracy_verified":False}
def save():
    (out/"staging_transfer.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
    print(json.dumps(report,indent=2),flush=True)

with zipfile.ZipFile(source) as z:
    all_names=[x.filename for x in z.infolist() if not x.is_dir()]
    assert len(all_names)==len(set(all_names))
    assert all(n.startswith(ROOT) and safe(n[len(ROOT):]) for n in all_names)
    assert z.testzip() is None
    names=set(all_names)
    index=load(z,"manifests/indexing_manifest.json")
    chunks=load(z,"manifests/chunks_manifest.json")
    figures=load(z,"manifests/figures_manifest.json")
    assert len(index)==len(chunks)==2573
    assert {x["chunk_id"] for x in index}=={x["chunk_id"] for x in chunks}
    search={}
    for rec in index:
        cid=rec["chunk_id"]
        assert re.fullmatch(r"fa2026_chunk_[a-f0-9]+",cid)
        data=z.read(ROOT+"search/"+cid+".md")
        assert sha(data)==rec["sha256"] and len(data)==rec["bytes"],"Manifest hash/size mismatch"
        key=rec["search_key"]
        assert pathlib.PurePosixPath(key).name==cid+".md"
        add(search,key,data,"text/markdown; charset=utf-8")
    assert len(search)==2573 and len([n for n in names if n.startswith(ROOT+"search/") and n.endswith(".md")])==2573
    report["search"]=upload(SEARCH,search)
    save()
    # The search bucket contains exclusively the exact verified Markdown files.
    try:
        report["index"]=make_index()
    except RuntimeError as e:
        report["index"]={"instance":INSTANCE,"created":False,"pending_reason":str(e)}
    save()
    assets={}
    image_names={n for n in names if n.startswith(ROOT+"images/")}
    by_basename=collections.defaultdict(list)
    for n in image_names:by_basename[pathlib.PurePosixPath(n).name].append(n)
    mapped=set()
    missing=0
    for rec in figures:
        localpath=str(rec.get("local_image_path","")).replace("\\","/")
        key=rec.get("r2_key")
        if not safe(key):missing+=1;continue
        matches=by_basename.get(pathlib.PurePosixPath(localpath).name,[])
        if len(matches)!=1:
            matches=by_basename.get(pathlib.PurePosixPath(key).name,[])
        if len(matches)!=1:missing+=1;continue
        n=matches[0]
        data=z.read(n)
        kind=mimetypes.guess_type(n)[0] or "application/octet-stream"
        if key in assets:
            if assets[key][0]!=data:raise RuntimeError("Conflicting figure R2 key")
        else:add(assets,key,data,kind)
        mapped.add(n)
    for n in sorted(names):
        relative=n[len(ROOT):]
        allowed=relative.startswith(("manifests/","structured/","tables/","previews/")) or n in image_names-mapped
        if not allowed:continue
        key="first-aid-2026/v3.6/"+relative
        add(assets,key,z.read(n),mimetypes.guess_type(n)[0] or "application/octet-stream")
    report["figure_manifest_count"]=len(figures)
    report["figure_records_without_resolved_asset"]=missing
    report["actual_image_files"]=len(image_names)
    report["original_pdf_in_archive"]=False
    report["asset_prefix"]="first-aid-2026/v3.6/"
    save()
    report["assets"]=upload(ASSETS,assets)
    save()
    print("Private staging transfer verified; clinical and application acceptance remain pending.")
