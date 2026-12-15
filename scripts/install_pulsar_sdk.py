#!/usr/bin/env python3
"""Descarga e instala pulsar-workersdk desde el repo privado en un commit fijo.

El token de GitHub se lee del BuildKit secret /run/secrets/github_token (o de
GITHUB_TOKEN si se ejecuta fuera de Docker). Nunca se imprime ni se guarda.
"""
from __future__ import annotations

import io
import os
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

REPO = os.environ.get("PULSAR_SDK_REPO", "nurvai-ai/pulsar-sdk").strip()
REF = os.environ.get("PULSAR_SDK_REF", "f58106a0b5d958536123631a515c954258f6b642").strip()


def read_token() -> str:
    secret = Path("/run/secrets/github_token")
    if secret.is_file():
        token = secret.read_text(encoding="utf-8").strip()
    else:
        token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token:
        raise SystemExit(
            "ERROR: falta el token de GitHub. Pasa --secret id=github_token,src=token.txt "
            "o define GITHUB_TOKEN (necesario para leer el repo privado pulsar-sdk)."
        )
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
    print(f"Descargando pulsar-sdk {REPO}@{REF[:12]}...", flush=True)
    with urllib.request.urlopen(req, timeout=120) as resp:
        archive = resp.read()
    print(f"Descargado ({len(archive)} bytes). Instalando python/ de pulsar-sdk...", flush=True)
    with tempfile.TemporaryDirectory(prefix="pulsar-sdk-") as tmp:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tf:
            try:
                tf.extractall(tmp, filter="data")
            except TypeError:
                # Python < 3.11.4 sin filtro de seguridad
                tf.extractall(tmp)
        roots = [p for p in Path(tmp).iterdir() if p.is_dir()]
        if len(roots) != 1 or not (roots[0] / "python").is_dir():
            raise SystemExit(f"ERROR: estructura inesperada del tarball de pulsar-sdk: {[p.name for p in roots]}")
        sdk_python = roots[0] / "python"
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "--no-cache-dir", str(sdk_python)],
            check=True,
        )
    print("pulsar-workersdk instalado correctamente.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
