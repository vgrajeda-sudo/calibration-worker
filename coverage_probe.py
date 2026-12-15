#!/usr/bin/env python3
"""Ejecuta board_coverage.analyse() del repo de calibración y escribe JSON.

Se corre como subproceso para poder reportar progreso a Pulsar mientras
analiza el video y para aislar imports de OpenCV/PyAV.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from calibration_env import calibration_repo_root


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--video", required=True, type=Path)
    parser.add_argument("--step", type=int, default=5)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()

    root = calibration_repo_root()
    sys.path.insert(0, str(root / "scripts"))
    import board_coverage  # noqa: E402

    result = board_coverage.analyse(args.video, args.step)
    cells = result["cells"]
    payload = {
        "video": result["video"],
        "size": list(result["size"]) if result.get("size") else None,
        "frames_sampled": int(result.get("frames_sampled") or 0),
        "frames_with_tags": int(result.get("frames_with_tags") or 0),
        "cells_hit": int(result.get("cells_hit") or 0),
        "cells_total": int(result.get("cells_total") or 0),
        "edge_pct": float(result.get("edge_pct") or 0.0),
        "cells": cells.tolist() if hasattr(cells, "tolist") else [list(row) for row in cells],
        "x_range": list(result["x_range"]) if result.get("x_range") else None,
        "y_range": list(result["y_range"]) if result.get("y_range") else None,
    }
    args.output.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
