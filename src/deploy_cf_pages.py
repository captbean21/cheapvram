#!/usr/bin/env python3
"""
Pure-Python Cloudflare Pages Direct Upload Deployer (Zero Node/Wrangler dependency).
Reads CF_API_TOKEN and CF_ACCOUNT_ID from ~/.config/cheapvram/cf.env (never prints secrets).
"""
import argparse
import base64
import hashlib
import json
import mimetypes
import os
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
ENV_PATH = Path(os.environ.get("CHEAPVRAM_CF_ENV", os.path.expanduser("~/.config/cheapvram/cf.env")))
PROJECT_NAME = os.environ.get("CF_PAGES_PROJECT", "cheapvram")
API_BASE = "https://api.cloudflare.com/client/v4"


def load_env(path: Path) -> dict[str, str]:
    cfg: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            cfg[k.strip()] = v.strip().strip('"').strip("'")
    return cfg


def api_json(method: str, url: str, token: str, payload: object = None) -> dict:
    headers = {"Authorization": f"Bearer {token}"}
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="ignore")
        raise RuntimeError(f"HTTP {e.code} on {method} {url}: {body[:300]}") from None


def file_hash_32(content: bytes, ext: str) -> str:
    # Match Wrangler's 32-hex-char asset hash (blake2b / sha256 16-byte digest of b64 + ext)
    b64 = base64.b64encode(content)
    h = hashlib.blake2b(b64 + ext.lstrip(".").encode("utf-8"), digest_size=16).hexdigest()
    return h


def ensure_project(account_id: str, token: str, project: str) -> str:
    url = f"{API_BASE}/accounts/{account_id}/pages/projects/{project}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            d = json.loads(r.read().decode("utf-8"))
            res = d.get("result") or {}
            prod_branch = res.get("production_branch") or "main"
            print(f"Project '{project}' exists -> subdomain: {res.get('subdomain')} (production_branch={prod_branch})")
            return prod_branch
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise RuntimeError(f"Unexpected HTTP {e.code} checking project") from None

    create_url = f"{API_BASE}/accounts/{account_id}/pages/projects"
    res = api_json("POST", create_url, token, {"name": project, "production_branch": "main"})
    prod_branch = res["result"].get("production_branch") or "main"
    print(f"Created project '{project}' -> subdomain: {res['result'].get('subdomain')} (production_branch={prod_branch})")
    return prod_branch


def post_multipart_deployment(
    account_id: str,
    token: str,
    project: str,
    manifest: dict[str, str],
    branch: str = "main",
) -> dict:
    boundary = f"----CheapVRAMBoundary{uuid.uuid4().hex}"
    parts: list[bytes] = []

    def add_field(name: str, val: str) -> None:
        parts.append(f"--{boundary}\r\n".encode())
        parts.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode())
        parts.append(f"{val}\r\n".encode())

    add_field("manifest", json.dumps(manifest))
    add_field("branch", branch)
    parts.append(f"--{boundary}--\r\n".encode())
    body = b"".join(parts)

    url = f"{API_BASE}/accounts/{account_id}/pages/projects/{project}/deployments"
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=45) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore")
        raise RuntimeError(f"Deployment HTTP {e.code}: {err_body[:400]}") from None


def deploy(branch: str = "main", dist_dir: Path | None = None, preview: bool = False) -> dict:
    cfg = load_env(ENV_PATH) if ENV_PATH.exists() else {}
    token = os.environ.get("CF_API_TOKEN") or cfg.get("CF_API_TOKEN", "")
    account_id = os.environ.get("CF_ACCOUNT_ID") or cfg.get("CF_ACCOUNT_ID", "")
    if not token or not account_id:
        print("Missing CF_API_TOKEN or CF_ACCOUNT_ID in cf.env", file=sys.stderr)
        sys.exit(1)

    target_dist = Path(dist_dir) if dist_dir else Path(os.environ.get("CHEAPVRAM_DIST_DIR", str(DIST)))
    prod_branch = ensure_project(account_id, token, PROJECT_NAME)
    if (preview or branch != "main") and branch == prod_branch:
        raise RuntimeError(
            f"Refusing preview deploy to branch='{branch}' because it matches production_branch='{prod_branch}'"
        )

    # 1. Scan dist/
    manifest: dict[str, str] = {}
    assets_by_hash: dict[str, dict] = {}
    for fp in sorted(target_dist.rglob("*")):
        if not fp.is_file():
            continue
        rel_path = fp.relative_to(target_dist)
        if fp.name.startswith(".") or any(part.startswith(".") for part in rel_path.parts):
            continue
        rel = "/" + str(rel_path).replace("\\", "/")
        raw = fp.read_bytes()
        h = file_hash_32(raw, fp.suffix)
        ctype, _ = mimetypes.guess_type(str(fp))
        if fp.suffix == ".xml":
            ctype = "application/xml"
        elif fp.suffix == ".json":
            ctype = "application/json"
        ctype = ctype or "application/octet-stream"
        manifest[rel] = h
        assets_by_hash[h] = {
            "key": h,
            "value": base64.b64encode(raw).decode("ascii"),
            "metadata": {"contentType": ctype},
            "base64": True,
        }

    # 2. Fetch upload JWT
    tok_res = api_json("GET", f"{API_BASE}/accounts/{account_id}/pages/projects/{PROJECT_NAME}/upload-token", token)
    jwt = tok_res["result"]["jwt"]

    # 3. Check missing hashes
    all_hashes = list(assets_by_hash.keys())
    missing_res = api_json("POST", f"{API_BASE}/pages/assets/check-missing", jwt, {"hashes": all_hashes})
    missing = missing_res.get("result") or []
    print(f"Total files: {len(manifest)} | Unique hashes: {len(all_hashes)} | Uploading missing: {len(missing)}")

    # 4. Upload missing assets in batches
    to_upload = [assets_by_hash[h] for h in missing if h in assets_by_hash]
    for i in range(0, len(to_upload), 25):
        batch = to_upload[i : i + 25]
        api_json("POST", f"{API_BASE}/pages/assets/upload", jwt, batch)

    # 5. Upsert all hashes
    api_json("POST", f"{API_BASE}/pages/assets/upsert-hashes", jwt, {"hashes": all_hashes})

    # 6. Finalize deployment
    dep = post_multipart_deployment(account_id, token, PROJECT_NAME, manifest, branch=branch)
    res = dep.get("result", {})
    mode_label = f"PREVIEW (branch={branch})" if branch != prod_branch else f"PRODUCTION (branch={branch})"
    print(f"Deployed [{mode_label}]! ID: {res.get('id')} | URL: {res.get('url')} | Production: https://{PROJECT_NAME}.pages.dev")
    return res


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Deploy CheapVRAM static dist/ to Cloudflare Pages.")
    parser.add_argument("--branch", default="main", help="Target Cloudflare Pages branch (default: main)")
    parser.add_argument("--dist-dir", default="", help="Override dist/ directory to upload")
    parser.add_argument("--preview", action="store_true", help="Enforce non-production preview branch check")
    args = parser.parse_args(argv)
    deploy(
        branch=args.branch,
        dist_dir=Path(args.dist_dir) if args.dist_dir else None,
        preview=args.preview,
    )


if __name__ == "__main__":
    main()
