#!/usr/bin/env python3
"""Transfer exactly the verified First Aid source PDF to private R2, without putting the Drive link or PDF in Git."""
import os, sys, json, hashlib, pathlib, time
import boto3, requests, gdown
from botocore.config import Config
from botocore.exceptions import ClientError
from boto3.s3.transfer import TransferConfig
from pypdf import PdfReader

ACCOUNT="00f798c44eedd58e5004a9fd606dfd5f"
BUCKET="santo-first-aid-2026-assets-staging"
KEY="first-aid/2026/source/first-aid-2026.pdf"
MANIFEST="first-aid-2026/v3.6/manifests/document_manifest.json"
DESCRIPTOR="_private-transfer/first-aid-original-20261208.json"
EXPECTED="94f24577915283f33cc9ff76f97b5f8d2f92971a7312df93296bddb92422830e"
SIZE=350472264
assert os.environ.get("CLOUDFLARE_ACCOUNT_ID")==ACCOUNT
TOKEN=os.environ["CLOUDFLARE_API_TOKEN"]
assert TOKEN
ROOT="https://api.cloudflare.com/client/v4"
BASE=f"/accounts/{ACCOUNT}"
R2=f"{BASE}/r2/buckets/{BUCKET}"
S=requests.Session()
S.headers["Authorization"]="Bearer "+TOKEN
report={"bucket":BUCKET,"key":KEY,"sha256":EXPECTED,"bytes":SIZE,"verified":False}
report_path=pathlib.Path(os.environ["REPORT_PATH"])
pdf=pathlib.Path(os.environ["RUNNER_TEMP"])/"first-aid-original.pdf"

def save():
    report_path.write_text(json.dumps(report,indent=2))
    print(json.dumps(report),flush=True)

def req(method,path,**kw):
    r=S.request(method,ROOT+path,timeout=(20,90),**kw)
    if not r.ok:raise RuntimeError(f"API {method} HTTP {r.status_code}")
    return r

def api(method,path,**kw):
    r=req(method,path,**kw).json()
    if not r.get("success"):raise RuntimeError("Cloudflare API unsuccessful")
    return r["result"]

def object_json(key):
    return req("GET",R2+"/objects/"+key).json()

def private():
    assert not api("GET",R2+"/domains/managed")["enabled"]
    d=api("GET",R2+"/domains/custom")
    assert not d["domains"]

def make_client(access,secret,session=None):
    return boto3.client("s3",endpoint_url=f"https://{ACCOUNT}.r2.cloudflarestorage.com",region_name="auto",
      aws_access_key_id=access,aws_secret_access_key=secret,aws_session_token=session,
      config=Config(signature_version="s3v4",s3={"addressing_style":"path"},retries={"max_attempts":5,"mode":"standard"},
                    request_checksum_calculation="when_required",response_checksum_validation="when_required"))

def absent_or_verify(client):
    try:
        h=client.head_object(Bucket=BUCKET,Key=KEY)
    except ClientError as e:
        if str(e.response.get("Error",{}).get("Code")) in ("404","NoSuchKey","NotFound"):
            return False
        raise
    assert h["ContentLength"]==SIZE,"Existing object length differs; no overwrite"
    verify(client)
    return True

def verify(client):
    h=client.head_object(Bucket=BUCKET,Key=KEY)
    assert h["ContentLength"]==SIZE
    assert h.get("ContentType")=="application/pdf"
    response=client.get_object(Bucket=BUCKET,Key=KEY)
    digest=hashlib.sha256();n=0
    body=response["Body"]
    try:
        for chunk in body.iter_chunks(chunk_size=8*1024*1024):
            digest.update(chunk);n+=len(chunk)
    finally:
        body.close()
    assert n==SIZE and digest.hexdigest()==EXPECTED,"Full R2 readback mismatch"
    report["readback_bytes"]=n
    report["readback_sha256"]=digest.hexdigest()

def get_client():
    # Verify the existing runner token; do not print or persist any credential.
    parent=None
    for path in (BASE+"/tokens/verify","/user/tokens/verify"):
        try:
            v=api("GET",path)
            if v.get("id") and v.get("status")=="active":
                parent=v["id"];break
        except Exception:pass
    if not parent:raise RuntimeError("Existing runner token identity unavailable")
    # Prefer short-lived credentials restricted to the exact PDF object.
    try:
        v=api("POST",BASE+"/r2/temp-access-credentials",json={
            "bucket":BUCKET,"parentAccessKeyId":parent,"ttlSeconds":3600,"objects":[KEY],
            "actions":["HeadObject","GetObject","PutObject","CreateMultipartUpload","UploadPart","CompleteMultipartUpload","AbortMultipartUpload","ListParts"]})
        c=make_client(v["accessKeyId"],v["secretAccessKey"],v["sessionToken"])
        already=absent_or_verify(c)
        report["credential_mode"]="temporary_object_scoped"
        return c,already
    except (RuntimeError,ClientError,KeyError):
        # R2-compatible API tokens can be used directly with their token ID and
        # SHA-256 of the token value. Same existing token, no new privileges.
        c=make_client(parent,hashlib.sha256(TOKEN.encode()).hexdigest())
        already=absent_or_verify(c)
        report["credential_mode"]="existing_runner_r2_token"
        return c,already

try:
    private()
    m=object_json(MANIFEST)
    assert m["document_sha256"]==EXPECTED and m["r2_pdf_key"]==KEY and m["total_physical_pages"]==869
    d=object_json(DESCRIPTOR)
    assert d["sha256"]==EXPECTED and d["bytes"]==SIZE
    # Connector stored the Drive ID in a private object, not a public repository.
    print("Downloading PDF to temporary runner storage (link suppressed)",flush=True)
    assert gdown.download(id=d["drive_file_id"],output=str(pdf),quiet=True)
    assert pdf.stat().st_size==SIZE
    with pdf.open("rb") as f:assert hashlib.file_digest(f,"sha256").hexdigest()==EXPECTED
    reader=PdfReader(str(pdf))
    assert not reader.is_encrypted and len(reader.pages)==869
    report["pages"]=len(reader.pages);report["source_validated"]=True
    print("Verified original SHA-256 and 869 physical pages",flush=True)
    client,already=get_client()
    if not already:
        client.upload_file(str(pdf),BUCKET,KEY,ExtraArgs={"ContentType":"application/pdf","Metadata":{"sha256":EXPECTED}},
          Config=TransferConfig(multipart_threshold=32*1024*1024,multipart_chunksize=32*1024*1024,max_concurrency=3))
        verify(client)
    private()
    report["verified"]=True;report["already_present"]=already
    # Remove only our private one-time transfer descriptor after verification.
    req("DELETE",R2+"/objects/"+DESCRIPTOR)
    report["descriptor_removed"]=True
    save()
except Exception as e:
    # Deliberately avoid logging exception values, URLs, or secret material.
    report["failure_type"]=type(e).__name__
    if isinstance(e,ClientError):
        report["s3_error_code"]=str(e.response.get("Error",{}).get("Code","unknown"))
    elif isinstance(e,RuntimeError):
        report["failure_reason"]=str(e)[:180]
    save()
    sys.exit(1)
finally:
    pdf.unlink(missing_ok=True)
