#!/usr/bin/env python3
"""Generates a Flatpak OCI static index (index/static), .flatpakrepo, and landing page."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def read_blob(oci_dir: Path, digest: str) -> dict:
    algo, hex_digest = digest.split(":", 1)
    blob_path = oci_dir / "blobs" / algo / hex_digest
    return json.loads(blob_path.read_text(encoding="utf-8"))


def build_index(
    oci_dir: Path,
    registry: str,
    repo_name: str,
    tag: str,
    pushed_digest: str | None = None,
) -> dict:
    index_json = json.loads((oci_dir / "index.json").read_text(encoding="utf-8"))
    manifests = index_json.get("manifests") or []
    if not manifests:
        raise RuntimeError(f"No manifests found in {oci_dir / 'index.json'}")

    desc = manifests[0]
    local_digest = desc["digest"]
    manifest = read_blob(oci_dir, local_digest)
    config = read_blob(oci_dir, manifest["config"]["digest"])

    media_type = manifest.get("mediaType") or desc.get(
        "mediaType", "application/vnd.oci.image.manifest.v1+json"
    )
    annotations: dict[str, str] = {}
    annotations.update(desc.get("annotations") or {})
    annotations.update(manifest.get("annotations") or {})

    labels: dict[str, str] = {}
    labels.update((config.get("config") or {}).get("Labels") or {})
    for key, value in annotations.items():
        if key.startswith("org.flatpak.") and key not in labels:
            labels[key] = value

    return {
        "Registry": registry.rstrip("/"),
        "Results": [
            {
                "Name": repo_name,
                "Images": [
                    {
                        "Tags": [tag],
                        "Digest": (pushed_digest or local_digest).strip(),
                        "MediaType": media_type,
                        "OS": config.get("os", "linux"),
                        "Architecture": config.get("architecture", "amd64"),
                        "Annotations": annotations,
                        "Labels": labels,
                    }
                ],
                "Lists": [],
            }
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--oci-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--registry", default="https://ghcr.io")
    parser.add_argument("--repo-name", required=True, help="Lowercase owner/repo on GHCR")
    parser.add_argument("--tag", default="stable")
    parser.add_argument("--digest", default="", help="Pushed manifest digest on GHCR")
    parser.add_argument("--pages-url", required=True, help="Public GitHub Pages base URL")
    parser.add_argument("--app-id", default="io.github.beckadd.RdpLauncher")
    args = parser.parse_args()

    pages_url = args.pages_url.rstrip("/")
    index_data = build_index(
        oci_dir=args.oci_dir,
        registry=args.registry,
        repo_name=args.repo_name,
        tag=args.tag,
        pushed_digest=args.digest or None,
    )

    out_dir: Path = args.out_dir
    index_dir = out_dir / "index"
    index_dir.mkdir(parents=True, exist_ok=True)
    (index_dir / "static").write_text(
        json.dumps(index_data, indent=2) + "\n", encoding="utf-8"
    )

    flatpakrepo = (
        "[Flatpak Repo]\n"
        "Title=RDP Launcher\n"
        f"Url=oci+{pages_url}\n"
        f"Homepage=https://github.com/{args.repo_name}\n"
        "Comment=Flatpak OCI repository for RDP Launcher (images served from GHCR)\n"
    )
    (out_dir / "rdp-launcher.flatpakrepo").write_text(flatpakrepo, encoding="utf-8")

    html = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>RDP Launcher — Flatpak OCI Repository</title>
  <style>
    body {{ font-family: system-ui, sans-serif; max-width: 720px; margin: 3rem auto; padding: 0 1.25rem; line-height: 1.6; }}
    pre {{ background: #f4f4f6; padding: 1rem; border-radius: 8px; overflow-x: auto; }}
    code {{ font-family: ui-monospace, monospace; }}
  </style>
</head>
<body>
  <h1>RDP Launcher Flatpak Repository</h1>
  <p>OCI images are hosted on <code>ghcr.io/{args.repo_name}</code> with the Flatpak OCI index served here.</p>
  <h2>Install</h2>
  <pre><code>flatpak install flathub com.freerdp.FreeRDP
flatpak remote-add --user --if-not-exists rdp-launcher {pages_url}/rdp-launcher.flatpakrepo
flatpak install --user rdp-launcher {args.app_id}</code></pre>
  <p><a href="./rdp-launcher.flatpakrepo">Download rdp-launcher.flatpakrepo</a> · <a href="https://github.com/{args.repo_name}">Source on GitHub</a></p>
</body>
</html>
"""
    (out_dir / "index.html").write_text(html, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
