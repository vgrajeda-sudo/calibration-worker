from __future__ import annotations

import json
from pathlib import Path

from calibration_core import (
    coverage_summary,
    failure_result,
    finalize_result,
    gate_thresholds,
    parse_frames_used,
    parse_reproj_stats,
    stage_recording,
)


def test_parse_reproj_stats_uses_px_lines():
    text = """
Normalized Residuals
Reprojection error (cam0):     mean 0.957, median 0.770, std: 0.730
Residuals
Reprojection error (cam0) [px]:     mean 0.57569018896, median 0.511812806952, std: 0.365904788889
"""
    assert parse_reproj_stats(text) == {"cam0": {"mean": 0.57569018896, "median": 0.511812806952}}


def test_parse_reproj_stats_stereo_both_cameras():
    text = """
Reprojection error (cam0) [px]:     mean 0.61, median 0.5, std: 0.4
Reprojection error (cam1) [px]:     mean 0.72, median 0.6, std: 0.5
"""
    stats = parse_reproj_stats(text)
    assert stats["cam0"]["mean"] == 0.61
    assert stats["cam1"] == {"mean": 0.72, "median": 0.6}


def test_parse_frames_used():
    assert parse_frames_used("Added 437 camera error terms\n") == 437
    assert parse_frames_used("", "Processed 437 images with 33 images used\n") == 33
    assert parse_frames_used("", "") is None


def test_coverage_summary_full_and_sparse():
    full = [[1] * 12 for _ in range(7)]
    cov = coverage_summary({
        "cells": full, "size": [1920, 1080],
        "x_range": [100, 1820], "y_range": [80, 1000],
        "frames_sampled": 100, "frames_with_tags": 100, "edge_pct": 20.0,
    })
    assert cov["coverage_grid_pct"] == 100.0
    assert cov["strict_reasons"] == []
    assert cov["center"] == 4

    sparse = [[0] * 12 for _ in range(7)]
    sparse[0][0] = 1
    cov = coverage_summary({
        "cells": sparse, "size": [1920, 1080],
        "x_range": [0, 10], "y_range": [0, 10],
        "frames_sampled": 10, "frames_with_tags": 10, "edge_pct": 0.0,
    })
    assert cov["coverage_grid_pct"] < 2.0
    reasons = " ".join(cov["strict_reasons"])
    assert "cobertura" in reasons and "centro" in reasons and "borde" in reasons


def test_stage_recording_mono_and_stereo(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "v.mp4").write_bytes(b"video")
    (src / "l.mp4").write_bytes(b"left")
    (src / "r.mp4").write_bytes(b"right")
    (src / "x.imu").write_bytes(b"imu-data")
    (src / "x.vts").write_bytes(b"vts-data")

    mono_work = tmp_path / "mono"
    mono_work.mkdir()
    stem = stage_recording(mono_work, "mono", {
        "video_path": src / "v.mp4", "imu_path": src / "x.imu", "vts_path": src / "x.vts",
    })
    assert stem == mono_work / "recording"
    assert (mono_work / "recording.mp4").read_bytes() == b"video"
    assert (mono_work / "recording.imu").read_bytes() == b"imu-data"

    stereo_work = tmp_path / "stereo"
    stereo_work.mkdir()
    stem = stage_recording(stereo_work, "stereo", {
        "video_left_path": src / "l.mp4", "video_right_path": src / "r.mp4",
        "imu_path": src / "x.imu", "vts_path": src / "x.vts",
    })
    assert stem == stereo_work / "recording"
    assert (stereo_work / "recording_L.mp4").read_bytes() == b"left"
    assert (stereo_work / "recording_R.mp4").read_bytes() == b"right"
    assert (stereo_work / "recording_L.imu").read_bytes() == (stereo_work / "recording_R.imu").read_bytes()
    assert (stereo_work / "recording_L.vts").read_bytes() == (stereo_work / "recording_R.vts").read_bytes()


def test_failure_and_finalize_result(tmp_path):
    root = Path(__file__).resolve().parent.parent / "vendor" / "calibration-estimate-camera-kalibr"
    if not root.is_dir():
        root = Path("/opt/calibration")
    if not root.is_dir():
        import pytest
        pytest.skip("repo de calibración no disponible en el entorno de tests")
    thresholds = gate_thresholds(root)
    result = finalize_result(
        failure_result("mono", "kalibr_camaras_fallo", thresholds),
        thresholds,
        timing={"total_sec": 1.2},
    )
    assert result["schema_version"] == "trinet-calibration-result/1"
    assert result["passed"] is False
    assert result["failure_reason"] == "kalibr_camaras_fallo"
    assert "issues" in result and result["thresholds"]["min_coverage_pct"] == 60.0
    json.dumps(result)
