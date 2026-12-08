#!/usr/bin/env python3
"""Inspect a local First Aid archive without publishing source content."""
import collections
import hashlib
import json
import os
import pathlib
import re
import sys
import zipfile

SOURCE = pathlib.Path(os.environ["SOURCE_ARCHIVE"])
REPORT_DIR = pathlib.Path(os.environ["REPORT_DIR"])
EXPECTED_SIZE = 707453560
EXPECTED_SHA256 = "0b71e411193ace6a3f3e3b0c7177bcdef95d1658dbec42dcad3b45d50cb97c3a"

def main():
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    size = SOURCE.stat().st_size
    if size != EXPECTED_SIZE:
        sys.exit(f"Size mismatch: {size}, expected {EXPECTED_SIZE}")
    digest = hashlib.sha256()
    with SOURCE.open("rb") as handle:
        for block in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(block)
    sha = digest.hexdigest()
    if sha != EXPECTED_SHA256:
        sys.exit("Source SHA-256 mismatch; refusing to inspect unverified archive")
    with zipfile.ZipFile(SOURCE, "r") as archive:
        files = [x for x in archive.infolist() if not x.is_dir()]
        extension_counts = collections.Counter()
        directory_counts = collections.Counter()
        directory_bytes = collections.Counter()
        suspicious_paths = []
        sample_index_files = []
        audit_json_files = []
        page_references = collections.Counter()
        for info in files:
            path = info.filename.replace("\\", "/")
            segments = path.split("/")
            if path.startswith("/") or any(s in (".", "..") for s in segments):
                suspicious_paths.append(path[:120])
            root = segments[0] if len(segments) > 1 else "(root)"
            directory_counts[root] += 1
            directory_bytes[root] += info.file_size
            extension_counts[pathlib.PurePosixPath(path).suffix.lower() or "(no extension)"] += 1
            if path.lower().endswith(".md") and len(sample_index_files) < 35:
                sample_index_files.append({"path":path,"bytes":info.file_size})
            if path.lower().endswith(".json") and ("report" in path.lower() or "manifest" in path.lower()) and len(audit_json_files) < 30:
                audit_json_files.append({"path":path,"bytes":info.file_size})
            for x in re.findall(r"(?:^|[/_-])(?:page|p)(?:[_-]?)(229|230|233|480)(?:[/_.-]|$)",path,re.IGNORECASE):
                page_references[x] += 1
        # Reading the entire archive validates CRCs, but no medical content is exported.
        corrupt = archive.testzip()
        if corrupt:
            sys.exit("ZIP CRC test failed for one member; refusing source publication")
    report = {
        "source": "Google Drive public link ID 1FZo8u7AlRo6itBrnI4CDR0tt3ezq5MpT",
        "archive_name": SOURCE.name,
        "archive_bytes":size, "sha256":sha, "size_verified":True,
        "sha256_verified":True, "zip_crc_verified":True,
        "entries":len(files), "total_uncompressed_bytes":sum(x.file_size for x in files),
        "extension_counts":dict(extension_counts.most_common()),
        "top_level_directory_counts":dict(directory_counts.most_common()),
        "top_level_directory_uncompressed_bytes":dict(directory_bytes.most_common()),
        "sample_markdown_paths":sample_index_files,
        "sample_report_json_paths":audit_json_files,
        "page_filename_reference_counts":dict(page_references),
        "suspicious_path_count":len(suspicious_paths),
        "note":"Metadata-only audit; no original PDF, figures, clinical text, or index content uploaded."
    }
    (REPORT_DIR/"archive_audit.json").write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding="utf-8")
    lines = [
        "# First Aid 2026 v3.6 — GitHub Runner source audit",
        f"- Exact Drive source bytes: **{size:,}**",
        f"- SHA-256: **{sha}** (verified)",
        f"- ZIP CRC: **passed**",
        f"- File entries: **{len(files):,}**",
        f"- Uncompressed bytes: **{sum(x.file_size for x in files):,}**",
        f"- Markdown files: **{extension_counts.get('.md',0):,}**",
        f"- JSON files: **{extension_counts.get('.json',0):,}**",
        f"- PDF files: **{extension_counts.get('.pdf',0):,}**",
        f"- Images (PNG/JPEG/WEBP): **{sum(extension_counts.get(x,0) for x in ('.png','.jpg','.jpeg','.webp')):,}**",
        f"- Unsafe archive path count: **{len(suspicious_paths)}**",
        "- No original source content is committed or uploaded as a GitHub artifact.",
        "- This verifies file integrity, NOT clinical fidelity, completeness or indexing readiness."
    ]
    (REPORT_DIR/"SUMMARY.md").write_text("\n".join(lines)+"\n",encoding="utf-8")
    print("\n".join(lines))
    if suspicious_paths:
        sys.exit("Archive includes unsafe paths; review required before any extraction.")

if __name__ == "__main__":
    main()
