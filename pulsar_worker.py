#!/usr/bin/env python3
"""Worker de Pulsar `camera_calibration`.

Reutiliza el pipeline del repo de calibración (export Trinet → Kalibr →
cobertura AprilGrid → converter → puerta calibration_qa.py) encapsulado en
esta imagen, sin Docker-in-Docker.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

from pulsar_workersdk import Task, Worker, config_from_env, setup_telemetry

from calibration_core import (
    convert_and_gate,
    coverage_summary,
    failure_result,
    finalize_result,
    gate_thresholds,
    parse_frames_used,
    parse_reproj_stats,
    stage_recording,
)
from calibration_env import calibration_repo_root
from kalibr_runner import (
    export_to_rosbag,
    kalibr_failure_reason,
    prepare_kalibr_config,
    probe_coverage,
    refit_mono_and_imu,
    run_kalibr,
    tail_text,
    update_imu_rate,
)
from pulsar_types import OUTPUT_FORMATS, decode_input

logger = logging.getLogger(__name__)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on", "si", "sí")


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        return default
    return max(minimum, value)


def _distortion_only_failure(report: dict[str, Any]) -> bool:
    issues = [str(issue) for issue in (report.get("issues") or [])]
    return bool(issues) and all(issue.startswith("distortion breaks at") for issue in issues)


class Progress:
    def __init__(self, task: Task):
        self.task = task
        self.pct = 0.0

    def update(self, pct: float, message: str) -> None:
        pct = max(self.pct, min(99.0, float(pct)))
        self.pct = pct
        logger.info("progreso: %.1f%% - %s", pct, message)
        self.task.report_progress(pct, message)

    def ticker(self, start: float, end: float, label: str, step: float = 0.5):
        state = {"pct": start, "last": time.monotonic()}

        def on_tick(elapsed: float) -> None:
            now = time.monotonic()
            if now - state["last"] < 10.0:
                return
            state["last"] = now
            state["pct"] = min(end, state["pct"] + step)
            self.update(state["pct"], f"{label} ({elapsed:.0f}s)")

        return on_tick


def _input_path(task: Task, key: str) -> Path | None:
    value = task.input.get(key)
    if value in (None, ""):
        return None
    return Path(task.input_path(key))


def _resolve_job(task: Task):
    in_ = decode_input(task.input)
    video = _input_path(task, "video_path")
    left = _input_path(task, "video_left_path")
    right = _input_path(task, "video_right_path")
    imu = Path(task.input_path("imu_path"))
    vts = Path(task.input_path("vts_path"))
    metadata = _input_path(task, "metadata_path")

    if left is not None or right is not None:
        if left is None or right is None:
            raise ValueError("stereo requiere video_left_path y video_right_path")
        if video is not None:
            raise ValueError("no se puede combinar video_path con video_left_path/video_right_path")
        mode = "stereo"
        files = {"video_left_path": left, "video_right_path": right}
    else:
        if video is None:
            raise ValueError("falta video_path (o video_left_path + video_right_path para stereo)")
        mode = "mono"
        files = {"video_path": video}

    files["imu_path"] = imu
    files["vts_path"] = vts
    if metadata is not None:
        files["metadata_path"] = metadata

    cam_fps = float(in_.cam_fps) if in_.cam_fps is not None and in_.cam_fps > 0 else 6.0
    coverage_step = int(in_.coverage_step) if in_.coverage_step is not None and in_.coverage_step > 0 else 5
    max_gyro = float(in_.max_gyro) if in_.max_gyro is not None else None
    options = {
        "cam_fps": cam_fps,
        "coverage_step": coverage_step,
        "max_gyro": max_gyro,
        "device_id": (in_.device_id or "").strip() or None,
    }
    return mode, files, options


def _workdir(task: Task) -> Path:
    try:
        imu_path = Path(task.input_path("imu_path"))
        # <shared>/<run_id>/input/<file> -> <shared>/<run_id>
        run_root = imu_path.parents[1]
        if run_root.is_dir():
            return Path(tempfile.mkdtemp(prefix="camera_calibration_", dir=str(run_root)))
    except Exception:
        pass
    return Path(tempfile.mkdtemp(prefix="camera_calibration_"))


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _write_outputs(task: Task, result: dict[str, Any], calibration_doc: dict[str, Any] | None) -> dict[str, Any]:
    result_path = task.output_path("calibration_result", "calibration_result.json")
    Path(result_path).write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")

    if result.get("passed") and calibration_doc is not None:
        cal_path = task.output_path("calibration_json", "calibration.json")
        Path(cal_path).write_text(json.dumps(calibration_doc, indent=2, ensure_ascii=False), encoding="utf-8")

    metrics = result.get("metrics") or {}
    out: dict[str, Any] = {
        "passed": bool(result.get("passed")),
        "scope": result.get("scope") or "",
    }
    if result.get("quality_tier"):
        out["quality_tier"] = result["quality_tier"]
    for key in ("reprojection_rms_px", "reprojection_median_px", "coverage_grid_pct"):
        value = metrics.get(key)
        if isinstance(value, (int, float)):
            out[key] = float(value)
    if isinstance(metrics.get("distortion_ok"), bool):
        out["distortion_ok"] = metrics["distortion_ok"]
    if result.get("failure_reason"):
        out["failure_reason"] = result["failure_reason"]
    return out


def _kalibr_image(root: Path) -> str | None:
    path = root / "config" / "kalibr_image.txt"
    try:
        return path.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def handler(task: Task) -> dict:
    started = time.monotonic()
    progress = Progress(task)

    mode, files, options = _resolve_job(task)
    root = calibration_repo_root()
    thresholds = gate_thresholds(root)
    kalibr_image = _kalibr_image(root)

    work = _workdir(task)
    try:
        progress.update(2, f"preparando captura {mode}")
        stem = stage_recording(work, mode, files)
        prepare_kalibr_config(work, root)

        progress.update(6, "exportando captura Trinet a rosbag")
        t_export = time.monotonic()
        rc_bag, timed_out_bag, rate, bag_log = export_to_rosbag(
            stem,
            work,
            mode == "stereo",
            options["cam_fps"],
            options["max_gyro"],
            root,
            on_tick=progress.ticker(6, 22, "exportando rosbag"),
            cancel_check=task.cancelled,
        )
        export_sec = time.monotonic() - t_export
        if rc_bag != 0 or timed_out_bag or not (work / "rec.bag").is_file():
            reason = (
                "exportacion_rosbag_timeout"
                if timed_out_bag
                else f"exportacion_rosbag_fallo: {tail_text(bag_log, 15, 800)}"
            )
            result = finalize_result(
                failure_result(
                    mode,
                    reason,
                    thresholds,
                    device_id=options["device_id"],
                    extra_metrics={"kalibr_exit_code": rc_bag},
                ),
                thresholds,
                timing={"export_sec": round(export_sec, 2)},
                kalibr_image=kalibr_image,
            )
            return _write_outputs(task, result, None)

        update_imu_rate(work, rate)

        progress.update(24, "calibrando con Kalibr")
        t_kalibr = time.monotonic()
        rc_k, timed_out_k, klog = run_kalibr(
            work,
            mode == "stereo",
            on_tick=progress.ticker(24, 78, "Kalibr"),
            cancel_check=task.cancelled,
            keep_bag=True,
        )
        kalibr_sec = time.monotonic() - t_kalibr
        if rc_k != 0 or timed_out_k or not (work / "camchain-imucam-rec.yaml").is_file():
            reason = kalibr_failure_reason(work, rc_k, timed_out_k)
            result = finalize_result(
                failure_result(
                    mode,
                    reason,
                    thresholds,
                    device_id=options["device_id"],
                    extra_metrics={"kalibr_exit_code": rc_k},
                ),
                thresholds,
                timing={"export_sec": round(export_sec, 2), "kalibr_sec": round(kalibr_sec, 2)},
                kalibr_image=kalibr_image,
            )
            return _write_outputs(task, result, None)

        progress.update(80, "calculando cobertura AprilGrid")
        t_cov = time.monotonic()
        coverage_by_cam: dict[str, dict[str, Any]] = {}
        coverage_errors: list[str] = []
        if mode == "mono":
            try:
                cov = probe_coverage(
                    work / "recording.mp4",
                    options["coverage_step"],
                    work,
                    "cam0",
                    root,
                    on_tick=progress.ticker(80, 86, "cobertura"),
                    cancel_check=task.cancelled,
                )
            except Exception as exc:  # noqa: BLE001
                coverage_errors.append(f"coverage_fallo cam0: {exc}")
                cov = {"cells": [], "size": None}
            coverage_by_cam["cam0"] = coverage_summary(cov)
        else:
            for cam, filename in (("cam0", "recording_L.mp4"), ("cam1", "recording_R.mp4")):
                try:
                    cov = probe_coverage(
                        work / filename,
                        options["coverage_step"],
                        work,
                        cam,
                        root,
                        on_tick=progress.ticker(80, 86, f"cobertura {cam}"),
                        cancel_check=task.cancelled,
                    )
                except Exception as exc:  # noqa: BLE001
                    coverage_errors.append(f"coverage_fallo {cam}: {exc}")
                    cov = {"cells": [], "size": None}
                coverage_by_cam[cam] = coverage_summary(cov)
        coverage_sec = time.monotonic() - t_cov

        progress.update(88, "convirtiendo y aplicando puerta de calidad")
        t_convert = time.monotonic()
        stats = parse_reproj_stats(
            _read_text(work / "results-imucam-rec.txt"),
            _read_text(work / "imucam.log"),
        )
        frames_used = parse_frames_used(
            _read_text(work / "imucam.log"),
            _read_text(work / "cams.log"),
        )
        try:
            calibration_doc, report = convert_and_gate(
                root,
                stem,
                mode,
                stats,
                coverage_by_cam,
                frames_used=frames_used,
                device_id_override=options["device_id"],
            )
        except Exception as exc:  # noqa: BLE001
            result = finalize_result(
                failure_result(
                    mode,
                    f"conversion_fallo: {exc}",
                    thresholds,
                    device_id=options["device_id"],
                ),
                thresholds,
                timing={
                    "export_sec": round(export_sec, 2),
                    "kalibr_sec": round(kalibr_sec, 2),
                    "coverage_sec": round(coverage_sec, 2),
                    "total_sec": round(time.monotonic() - started, 2),
                },
                kalibr_image=kalibr_image,
            )
            return _write_outputs(task, result, None)
        if coverage_errors:
            report.setdefault("issues", []).extend(coverage_errors)
            report["passed"] = False

        refit_attempted = False
        refit_sec = 0.0
        refit_info: dict[str, Any] = {}
        if (
            mode == "mono"
            and not report.get("passed")
            and _distortion_only_failure(report)
            and _env_bool("CALIBRATION_REFIT_ENABLED", True)
        ):
            refit_attempted = True
            refit_coeffs = _env_int("CALIBRATION_REFIT_COEFFS", 2, 1)
            refit_step = _env_int("CALIBRATION_REFIT_STEP", 15, 1)
            progress.update(88, "refit de distorsión")
            ok_refit, refit_log, refit_sec, refit_err = refit_mono_and_imu(
                work,
                work / "recording.mp4",
                root,
                coeffs=refit_coeffs,
                step=refit_step,
                on_tick=progress.ticker(88, 95, "refit"),
                cancel_check=task.cancelled,
            )
            if ok_refit:
                stats = parse_reproj_stats(
                    _read_text(work / "results-imucam-rec.txt"),
                    _read_text(work / "imucam.log"),
                )
                frames_used = parse_frames_used(
                    _read_text(work / "imucam.log"),
                    _read_text(work / "cams.log"),
                )
                try:
                    cal_refit, report_refit = convert_and_gate(
                        root,
                        stem,
                        mode,
                        stats,
                        coverage_by_cam,
                        frames_used=frames_used,
                        device_id_override=options["device_id"],
                    )
                    calibration_doc, report = cal_refit, report_refit
                    refit_info = {
                        "refit_attempted": True,
                        "refit_used": True,
                        "refit_sec": round(refit_sec, 2),
                        "refit_coeffs": refit_coeffs,
                    }
                except Exception as exc:  # noqa: BLE001
                    refit_info = {
                        "refit_attempted": True,
                        "refit_used": False,
                        "refit_sec": round(refit_sec, 2),
                        "refit_error": f"conversion_post_refit_fallo: {exc}"[:500],
                    }
            else:
                refit_info = {
                    "refit_attempted": True,
                    "refit_used": False,
                    "refit_sec": round(refit_sec, 2),
                    "refit_error": (refit_err or "refit_fallo")[:500],
                }
            report.setdefault("metrics", {}).update(refit_info)

        convert_sec = time.monotonic() - t_convert

        timing = {
            "export_sec": round(export_sec, 2),
            "kalibr_sec": round(kalibr_sec, 2),
            "coverage_sec": round(coverage_sec, 2),
            "convert_sec": round(convert_sec, 2),
            "total_sec": round(time.monotonic() - started, 2),
        }
        if refit_attempted:
            timing["refit_sec"] = round(refit_sec, 2)

        result = finalize_result(
            report,
            thresholds,
            timing=timing,
            kalibr_image=kalibr_image,
        )

        progress.update(97, "escribiendo resultados")
        output = _write_outputs(task, result, calibration_doc if result["passed"] else None)
        task.report_metrics(compute_used={"cpu_seconds": round(time.monotonic() - started, 2)})
        return output
    finally:
        shutil.rmtree(work, ignore_errors=True)


async def main() -> None:
    cfg = config_from_env()
    shutdown_telemetry = setup_telemetry(cfg.code)
    try:
        worker = Worker(cfg, handler, output_formats=OUTPUT_FORMATS, max_workers=1)
        await worker.run()
    finally:
        shutdown_telemetry()


if __name__ == "__main__":
    asyncio.run(main())
