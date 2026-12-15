"""Localiza el repo de calibración (pinneado por commit en la imagen)."""
from __future__ import annotations

import os
from pathlib import Path


def calibration_repo_root() -> Path:
    raw = os.environ.get("CALIBRATION_REPO_ROOT", "").strip()
    if raw:
        path = Path(raw)
        if path.is_dir():
            return path.resolve()
        raise FileNotFoundError(f"CALIBRATION_REPO_ROOT no existe: {path}")
    here = Path(__file__).resolve().parent
    for candidate in (here / "vendor" / "calibration-estimate-camera-kalibr", Path("/opt/calibration")):
        if candidate.is_dir():
            return candidate.resolve()
    raise FileNotFoundError(
        "No se encontró el repo de calibración. Define CALIBRATION_REPO_ROOT o monta /opt/calibration."
    )
