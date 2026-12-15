#!/usr/bin/env python3
"""Descarga el repo privado de calibración en un commit fijo a /opt/calibration."""
from __future__ import annotations

import io
import os
import shutil
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

REPO = os.environ.get("CALIBRATION_REPO", "nurvai-ai/calibration-estimate-camera-kalibr").strip()
REF = os.environ.get("CALIBRATION_REPO_REF", "e698b9c058f143127e5eafa24ec19fc6e3f7fe2a").strip()
TARGET = Path(os.environ.get("CALIBRATION_INSTALL_DIR", "/opt/calibration"))


def read_token() -> str:
    secret = Path("/run/secrets/github_token")
    if secret.is_file():
        token = secret.read_text(encoding="utf-8").strip()
    else:
        token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token:
        raise SystemExit("ERROR: falta token de GitHub para descargar el repo privado de calibración.")
    return token


def main() -> int:
    token = read_token()
    url = f"https://api.github.com/repos/{REPO}/tarball/{REF}"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "calibration-worker-build",
        },
    )
    print(f"Descargando repo de calibración {REPO}@{REF[:12]}...", flush=True)
    with urllib.request.urlopen(req, timeout=120) as resp:
        archive = resp.read()
    with tempfile.TemporaryDirectory(prefix="calibration-repo-") as tmp:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tf:
            try:
                tf.extractall(tmp, filter="data")
            except TypeError:
                tf.extractall(tmp)
        roots = [p for p in Path(tmp).iterdir() if p.is_dir()]
        if len(roots) != 1 or not (roots[0] / "scripts" / "trinet_to_rosbag.py").is_file():
            raise SystemExit(f"ERROR: estructura inesperada del tarball de calibración: {[p.name for p in roots]}")
        if TARGET.exists():
            shutil.rmtree(TARGET)
        TARGET.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(roots[0], TARGET)
    print(f"Repo de calibración instalado en {TARGET}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
