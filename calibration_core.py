"""Lógica de calibración: staging, parseo, gate y armado de resultados."""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any

RESULT_SCHEMA_VERSION = "trinet-calibration-result/1"

# Umbrales del "watcher" estricto (quality_tier=perfect/review). No bloquean
# la publicación: la puerta que decide passed/failed es calibration_qa.py.
STRICT_MAX_RMS_PX = 1.0
STRICT_MIN_COVERAGE_PCT = 70.0
STRICT_MIN_CENTER_CELLS = 2
STRICT_MIN_CORNER_CELLS = 2
STRICT_MIN_EDGE_CELLS = 4
STRICT_RANGE_MARGIN_FRAC = 0.15


def gate_thresholds(root: Path) -> dict[str, Any]:
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    import calibration_qa as qa  # noqa: E402

    return {
        "max_reprojection_rms_px": float(qa.MAX_REPROJ_RMS_PX),
        "max_reprojection_mean_px": float(qa.REPROJ_MEAN_HARD_CAP_PX),
        "max_reprojection_median_px": float(qa.MAX_REPROJ_RMS_PX),
        "min_coverage_pct": float(qa.MIN_COVERAGE_PCT),
        "max_stereo_reprojection_rms_px": float(qa.MAX_STEREO_REPROJ_RMS_PX),
        "stereo_baseline_rel_tol": 1e-3,
        "quality_tier": {
            "max_rms_px": STRICT_MAX_RMS_PX,
            "min_coverage_pct": STRICT_MIN_COVERAGE_PCT,
            "min_center_cells": STRICT_MIN_CENTER_CELLS,
            "min_corner_cells": STRICT_MIN_CORNER_CELLS,
            "min_edge_cells": STRICT_MIN_EDGE_CELLS,
            "range_margin_frac": STRICT_RANGE_MARGIN_FRAC,
        },
    }


def _link_or_copy(src: Path, dst: Path) -> None:
    src = src.resolve()
    if not src.is_file():
        raise FileNotFoundError(f"no existe el archivo de entrada: {src}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def stage_recording(work: Path, mode: str, sources: dict[str, Path]) -> Path:
    """Deja los archivos con los nombres que espera el repo de calibración.

    Mono:   work/recording.mp4 + .imu + .vts (+ .metadata.json)
    Stereo: work/recording_L/R.mp4 + recording_L/R.imu + recording_L/R.vts
            (el repo verifica que IMU/VTS de L y R sean idénticos byte a byte).
    """
    stem = work / "recording"
    if mode == "mono":
        _link_or_copy(sources["video_path"], work / "recording.mp4")
        _link_or_copy(sources["imu_path"], work / "recording.imu")
        _link_or_copy(sources["vts_path"], work / "recording.vts")
        metadata = sources.get("metadata_path")
        if metadata is not None:
            _link_or_copy(metadata, work / "recording.metadata.json")
        return stem

    if mode == "stereo":
        _link_or_copy(sources["video_left_path"], work / "recording_L.mp4")
        _link_or_copy(sources["video_right_path"], work / "recording_R.mp4")
        _link_or_copy(sources["imu_path"], work / "recording_L.imu")
        _link_or_copy(sources["imu_path"], work / "recording_R.imu")
        _link_or_copy(sources["vts_path"], work / "recording_L.vts")
        _link_or_copy(sources["vts_path"], work / "recording_R.vts")
        metadata = sources.get("metadata_path")
        if metadata is not None:
            _link_or_copy(metadata, work / "recording.metadata.json")
        return stem

    raise ValueError(f"modo de calibración desconocido: {mode!r}")


_REPROJ_RE = re.compile(
    r"Reprojection error \(cam(\d)\) \[px\]:\s+mean\s+([0-9.eE+-]+)"
    r"(?:,\s*median\s+([0-9.eE+-]+))?"
)


def parse_reproj_stats(*texts: str) -> dict[str, dict[str, float | None]]:
    """Extrae mean/median de reproyección (px) por cámara.

    Acepta results-imucam-rec.txt o el bloque final de imucam.log. Se queda
    con la última línea de cada cámara (resultado tras optimizar).
    """
    stats: dict[str, dict[str, float | None]] = {}
    for text in texts:
        if not text:
            continue
        for match in _REPROJ_RE.finditer(text):
            cam = f"cam{match.group(1)}"
            mean = float(match.group(2))
            median = float(match.group(3)) if match.group(3) is not None else None
            stats[cam] = {"mean": mean, "median": median}
    return stats


def parse_frames_used(imucam_log: str, cams_log: str = "") -> int | None:
    """Frames usados: 'Added N camera error terms' en imucam.log (o images used)."""
    added = [int(m.group(1)) for m in re.finditer(r"Added\s+(\d+)\s+camera error terms", imucam_log or "")]
    if added:
        return sum(added)
    matches = re.findall(r"Processed\s+\d+\s+images\s+with\s+(\d+)\s+images used", cams_log or "")
    if matches:
        return int(matches[-1])
    return None


def coverage_summary(cov: dict[str, Any]) -> dict[str, Any]:
    cells = cov.get("cells") or []
    rows = len(cells)
    cols = len(cells[0]) if rows and isinstance(cells[0], list) else 0
    total = rows * cols
    hit = sum(1 for r in cells for v in r if int(v) > 0)
    pct = 100.0 * hit / total if total else 0.0

    center = sum(int(cells[r][c]) for r in range(3, min(5, rows)) for c in range(5, min(7, cols)))
    corners = {
        "sup-izq": sum(int(cells[r][c]) for r in range(0, min(2, rows)) for c in range(0, min(2, cols))),
        "sup-der": sum(int(cells[r][c]) for r in range(0, min(2, rows)) for c in range(max(0, cols - 2), cols)),
        "inf-izq": sum(int(cells[r][c]) for r in range(max(0, rows - 2), rows) for c in range(0, min(2, cols))),
        "inf-der": sum(int(cells[r][c]) for r in range(max(0, rows - 2), rows) for c in range(max(0, cols - 2), cols)),
    }
    edges = {
        "izq": sum(int(cells[r][c]) for r in range(rows) for c in range(0, min(2, cols))),
        "der": sum(int(cells[r][c]) for r in range(rows) for c in range(max(0, cols - 2), cols)),
        "sup": sum(int(cells[r][c]) for r in range(0, min(2, rows)) for c in range(cols)),
        "inf": sum(int(cells[r][c]) for r in range(max(0, rows - 2), rows) for c in range(cols)),
    }

    strict_reasons: list[str] = []
    if pct < STRICT_MIN_COVERAGE_PCT:
        strict_reasons.append(f"cobertura {pct:.1f}% < {STRICT_MIN_COVERAGE_PCT:.0f}%")
    if center < STRICT_MIN_CENTER_CELLS:
        strict_reasons.append(f"centro con {center} celdas (< {STRICT_MIN_CENTER_CELLS})")
    for name, count in corners.items():
        if count < STRICT_MIN_CORNER_CELLS:
            strict_reasons.append(f"esquina {name} con {count} celdas (< {STRICT_MIN_CORNER_CELLS})")
    for name, count in edges.items():
        if count < STRICT_MIN_EDGE_CELLS:
            strict_reasons.append(f"borde {name} con {count} celdas (< {STRICT_MIN_EDGE_CELLS})")

    size = cov.get("size") or [1920, 1080]
    w, h = int(size[0]), int(size[1])
    xr, yr = cov.get("x_range"), cov.get("y_range")
    if not xr or not yr:
        strict_reasons.append("sin detecciones de tablero")
    else:
        margin = STRICT_RANGE_MARGIN_FRAC
        if xr[0] > margin * w:
            strict_reasons.append(f"no llegó al borde izquierdo (x min {xr[0]:.0f} > {margin * w:.0f})")
        if xr[1] < (1 - margin) * w:
            strict_reasons.append(f"no llegó al borde derecho (x max {xr[1]:.0f} < {(1 - margin) * w:.0f})")
        if yr[0] > margin * h:
            strict_reasons.append(f"no llegó al borde superior (y min {yr[0]:.0f} > {margin * h:.0f})")
        if yr[1] < (1 - margin) * h:
            strict_reasons.append(f"no llegó al borde inferior (y max {yr[1]:.0f} < {(1 - margin) * h:.0f})")

    return {
        "coverage_grid_pct": round(pct, 2),
        "cells_hit": hit,
        "cells_total": total,
        "frames_sampled": int(cov.get("frames_sampled") or 0),
        "frames_with_tags": int(cov.get("frames_with_tags") or 0),
        "edge_pct": round(float(cov.get("edge_pct") or 0.0), 2),
        "center": center,
        "corners": corners,
        "edges": edges,
        "x_range": list(xr) if xr else None,
        "y_range": list(yr) if yr else None,
        "strict_reasons": strict_reasons,
    }


def _import_calibration(root: Path):
    for p in (str(root / "scripts"), str(root)):
        if p not in sys.path:
            sys.path.insert(0, p)
    import yaml  # noqa: E402
    import calibration_qa as qa  # noqa: E402
    import kalibr_stereo_to_calibration_json as k2s  # noqa: E402
    import kalibr_to_calibration_json as k2j  # noqa: E402
    import validate_calibration as vc  # noqa: E402
    from recording_layout import find_stereo_recording  # noqa: E402
    from shutter import shutter_info  # noqa: E402
    from trinet_tools.reader import read_imu, read_vts  # noqa: E402

    return yaml, qa, k2j, k2s, vc, find_stereo_recording, shutter_info, read_imu, read_vts


def _merge_metrics(
    mode: str,
    cal: dict[str, Any],
    stats: dict[str, dict[str, Any]],
    coverage_by_cam: dict[str, dict[str, Any]],
    distortion_by_cam: dict[str, dict[str, Any]],
    frames_used: int | None,
) -> tuple[dict[str, Any], bool, float | None, float | None, float | None]:
    distortion_ok = all(bool(v.get("ok")) for v in distortion_by_cam.values())
    if mode == "mono":
        intr = cal["intrinsics"]
        cov = coverage_by_cam.get("cam0") or {}
        metrics = {
            "reprojection_rms_px": intr.get("reprojection_rms_px"),
            "reprojection_median_px": intr.get("reprojection_median_px"),
            "coverage_grid_pct": cov.get("coverage_grid_pct"),
            "distortion_ok": distortion_ok,
            "frames_used": intr.get("num_frames_used"),
            "imu_rate_hz": (cal.get("imu") or {}).get("sample_rate_hz"),
            "timeshift_cam_imu_sec": (cal.get("extrinsics") or {}).get("timeshift_cam_imu_sec"),
            "coverage": cov,
            "distortion": distortion_by_cam,
        }
        rms = intr.get("reprojection_rms_px")
        median = intr.get("reprojection_median_px")
        cov_pct = cov.get("coverage_grid_pct")
        return metrics, distortion_ok, rms, median, cov_pct

    cameras: dict[str, Any] = {}
    rms_values, median_values, cov_values = [], [], []
    for cam in ("cam0", "cam1"):
        intr = cal["cameras"][cam]["intrinsics"]
        cov = coverage_by_cam.get(cam) or {}
        stats_cam = stats.get(cam) or {}
        rms = intr.get("reprojection_rms_px")
        median = stats_cam.get("median")
        cov_pct = cov.get("coverage_grid_pct")
        rms_values.append(rms)
        median_values.append(median)
        cov_values.append(cov_pct)
        cameras[cam] = {
            "reprojection_rms_px": rms,
            "reprojection_median_px": median,
            "coverage_grid_pct": cov_pct,
            "distortion_ok": bool((distortion_by_cam.get(cam) or {}).get("ok")),
            "distortion": distortion_by_cam.get(cam),
            "timeshift_cam_imu_s": cal["cameras"][cam].get("timeshift_cam_imu_s"),
            "coverage": cov,
        }
    worst_rms = max(rms_values) if all(v is not None for v in rms_values) else None
    worst_median = max(median_values) if all(v is not None for v in median_values) else None
    min_cov = min(cov_values) if all(v is not None for v in cov_values) else None
    metrics = {
        "reprojection_rms_px": worst_rms,
        "reprojection_median_px": worst_median,
        "coverage_grid_pct": min_cov,
        "distortion_ok": distortion_ok,
        "baseline_m": (cal.get("stereo") or {}).get("baseline_m"),
        "stereo_reprojection_rms_px": (cal.get("stereo") or {}).get("reprojection_rms_px"),
        "imu_rate_hz": (cal.get("imu") or {}).get("rate_hz"),
        "cameras": cameras,
    }
    return metrics, distortion_ok, worst_rms, worst_median, min_cov


def convert_and_gate(
    root: Path,
    stem: Path,
    mode: str,
    stats: dict[str, dict[str, Any]],
    coverage_by_cam: dict[str, dict[str, Any]],
    *,
    frames_used: int | None = None,
    device_id_override: str | None = None,
    shutter_mode: str = "auto",
    line_delay_us: float | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Construye el JSON de calibración y aplica calibration_qa.py.

    Retorna (calibration_doc, report_dict_sin_resultado_final). Lanza
    RuntimeError si no se puede leer la salida de Kalibr o falta device_id.
    """
    yaml, qa, k2j, k2s, vc, find_stereo_recording, shutter_info, read_imu, read_vts = _import_calibration(root)
    work = stem.parent
    camchain_path = work / "camchain-imucam-rec.yaml"
    if not camchain_path.is_file():
        raise RuntimeError("no existe camchain-imucam-rec.yaml producido por Kalibr")
    chain = yaml.safe_load(camchain_path.read_text(encoding="utf-8"))

    if mode == "mono":
        imu = read_imu(str(stem.with_suffix(".imu")))
        vts = read_vts(str(stem.with_suffix(".vts")))
        device_id = (device_id_override or imu.header.device_id_hex or "").strip()
        if not device_id:
            raise RuntimeError("sin_device_id: el .imu no trae device_id en cabecera")
        cam0 = chain["cam0"]
        st0 = stats.get("cam0") or {}
        cov0 = coverage_by_cam.get("cam0") or coverage_summary({"cells": [], "size": None})
        cal = k2j.build_calibration(
            cam0,
            device_id=device_id,
            recording=stem.name,
            camchain_name=camchain_path.name,
            fsync_enabled=bool(imu.header.fsync_enabled),
            sample_rate_hz=imu.actual_rate_hz,
            reproj_rms=st0.get("mean"),
            reproj_median=st0.get("median"),
            frames_used=frames_used,
            coverage_pct=cov0.get("coverage_grid_pct"),
            warnings=[],
            shutter=shutter_info(vts, cam0["resolution"][1], shutter_mode, line_delay_us),
        )
        issues = list(vc.validate_doc(cal))
        if st0.get("mean") is None:
            issues.append("sin reprojección en results-imucam-rec.txt (reprojection_rms_px ausente)")
        distortion_by_cam = {"cam0": qa.check_distortion_validity(cal["intrinsics"])}
    elif mode == "stereo":
        rec = find_stereo_recording(stem)
        imu = read_imu(str(rec.imu))
        vts = read_vts(str(rec.vts))
        device_id = (device_id_override or imu.header.device_id_hex or "").strip()
        if not device_id:
            raise RuntimeError("sin_device_id: el .imu no trae device_id en cabecera")
        if "cam0" not in chain or "cam1" not in chain:
            raise RuntimeError("camchain-imucam-rec.yaml no tiene cam0 y cam1")
        means = {cam: (stats.get(cam) or {}).get("mean") for cam in ("cam0", "cam1")}
        frames_map = {cam: frames_used for cam in ("cam0", "cam1")} if frames_used is not None else None
        cal = k2s.build_stereo_calibration(
            chain,
            device_id=device_id,
            rate_hz=imu.actual_rate_hz,
            fsync_enabled=bool(imu.header.fsync_enabled),
            reproj_rms=means,
            frames_used=frames_map,
            warnings=[],
            recording=rec.group,
            camchain_name=camchain_path.name,
            shutter=shutter_info(vts, chain["cam0"]["resolution"][1], shutter_mode, line_delay_us),
        )
        cov_values = {}
        for cam in ("cam0", "cam1"):
            cov = coverage_by_cam.get(cam) or {}
            cov_pct = cov.get("coverage_grid_pct")
            cov_values[cam] = cov_pct
            cal["cameras"][cam]["intrinsics"]["coverage_grid_pct"] = cov_pct
        stereo_rms = max(means.values()) if all(v is not None for v in means.values()) else None
        cal["stereo"]["reprojection_rms_px"] = stereo_rms
        issues = list(vc.validate_doc(cal))
        if any(v is None for v in means.values()):
            issues.append("sin reprojección para alguna cámara en results-imucam-rec.txt")
        if any(v is None for v in cov_values.values()):
            issues.append("sin cobertura para alguna cámara")
        distortion_by_cam = {
            cam: qa.check_distortion_validity(cal["cameras"][cam]["intrinsics"])
            for cam in ("cam0", "cam1")
        }
    else:
        raise ValueError(f"modo desconocido: {mode}")

    metrics, distortion_ok, rms, median, cov_pct = _merge_metrics(
        mode, cal, stats, coverage_by_cam, distortion_by_cam, frames_used
    )

    strict_reasons: list[str] = []
    if mode == "mono":
        if rms is None or not (float(rms) < STRICT_MAX_RMS_PX):
            strict_reasons.append(f"RMS {rms} >= {STRICT_MAX_RMS_PX}")
        strict_reasons.extend((coverage_by_cam.get("cam0") or {}).get("strict_reasons") or [])
    else:
        for cam in ("cam0", "cam1"):
            cam_rms = (stats.get(cam) or {}).get("mean")
            if cam_rms is None or not (float(cam_rms) < STRICT_MAX_RMS_PX):
                strict_reasons.append(f"{cam}: RMS {cam_rms} >= {STRICT_MAX_RMS_PX}")
            for reason in ((coverage_by_cam.get(cam) or {}).get("strict_reasons") or []):
                strict_reasons.append(f"{cam}: {reason}")

    passed = len(issues) == 0
    quality_tier = ""
    if passed:
        quality_tier = "perfect" if not strict_reasons else "review"

    report = {
        "passed": passed,
        "scope": mode,
        "device_id": device_id,
        "metrics": metrics,
        "issues": issues,
        "strict_issues": strict_reasons,
        "distortion_ok": distortion_ok,
        "reprojection_rms_px": rms,
        "reprojection_median_px": median,
        "coverage_grid_pct": cov_pct,
        "quality_tier": quality_tier,
    }
    return cal, report


def failure_result(
    mode: str,
    reason: str,
    thresholds: dict[str, Any],
    *,
    issues: list[str] | None = None,
    device_id: str | None = None,
    extra_metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    issue_list = list(issues or [])
    if reason and reason not in issue_list:
        issue_list.insert(0, reason)
    return {
        "schema_version": RESULT_SCHEMA_VERSION,
        "passed": False,
        "scope": mode,
        "device_id": device_id or "",
        "metrics": dict(extra_metrics or {}),
        "thresholds": thresholds,
        "issues": issue_list,
        "strict_issues": [],
        "failure_reason": reason or "; ".join(issue_list),
        "quality_tier": "",
    }


def finalize_result(
    report: dict[str, Any],
    thresholds: dict[str, Any],
    *,
    timing: dict[str, float] | None = None,
    kalibr_image: str | None = None,
) -> dict[str, Any]:
    issues = list(report.get("issues") or [])
    passed = bool(report.get("passed")) and len(issues) == 0
    failure_reason = "" if passed else "; ".join(issues)
    result: dict[str, Any] = {
        "schema_version": RESULT_SCHEMA_VERSION,
        "passed": passed,
        "scope": report.get("scope"),
        "device_id": report.get("device_id") or "",
        "metrics": report.get("metrics") or {},
        "thresholds": thresholds,
        "issues": issues,
        "strict_issues": list(report.get("strict_issues") or []),
        "failure_reason": failure_reason,
        "quality_tier": report.get("quality_tier") if passed else "",
    }
    if timing:
        result["timing"] = timing
    if kalibr_image:
        result["kalibr_image"] = kalibr_image
    return result
