"""Corre export → Kalibr → cobertura dentro del contenedor del worker.

A diferencia de scripts/run_kalibr_calibration.sh del repo de calibración,
aquí NO se usa `docker run` (no hay Docker-in-Docker): Kalibr ya vive en la
misma imagen que este worker. Solo se replica el mismo flujo y parches.
"""
from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_TIMEOUT = int(os.environ.get("KALIBR_TIMEOUT_SEC", "3600") or 3600)


def _resolve_bash() -> str:
    return shutil.which("bash") or "/bin/bash"


def _terminate(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name != "nt":
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        else:
            proc.terminate()
    except Exception:
        try:
            proc.terminate()
        except Exception:
            pass
    try:
        proc.wait(timeout=10)
    except Exception:
        try:
            if os.name != "nt":
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            else:
                proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=5)
        except Exception:
            pass


def run_process(
    cmd: list[str],
    log_path: Path,
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    timeout: int = DEFAULT_TIMEOUT,
    on_tick=None,
    tick_seconds: float = 10.0,
    cancel_check=None,
) -> tuple[int, bool]:
    """Ejecuta un comando redirigiendo salida a log_path y reportando ticks.

    Retorna (returncode, timed_out). 124 = timeout, 130 = cancelado.
    """
    log_path.parent.mkdir(parents=True, exist_ok=True)
    kwargs: dict = {}
    if os.name != "nt":
        kwargs["start_new_session"] = True
    with log_path.open("w", encoding="utf-8", errors="replace") as log_file:
        log_file.write("CMD: " + " ".join(str(x) for x in cmd) + "\n\n")
        log_file.flush()
        proc = subprocess.Popen(
            [str(x) for x in cmd],
            cwd=str(cwd) if cwd is not None else None,
            env=env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            **kwargs,
        )
        started = time.monotonic()
        last_tick = started
        while True:
            rc = proc.poll()
            if rc is not None:
                return rc, False
            now = time.monotonic()
            elapsed = now - started
            if timeout and timeout > 0 and elapsed > timeout:
                _terminate(proc)
                log_file.write(f"\nTIMEOUT after {timeout}s\n")
                log_file.flush()
                return 124, True
            if cancel_check is not None:
                try:
                    if cancel_check():
                        _terminate(proc)
                        log_file.write("\nCANCELLED\n")
                        log_file.flush()
                        return 130, False
                except Exception:
                    pass
            if on_tick is not None and (now - last_tick) >= tick_seconds:
                try:
                    on_tick(elapsed)
                except Exception:
                    pass
                last_tick = now
            time.sleep(0.5)


def tail_text(path: Path, lines: int = 20, max_chars: int = 1200) -> str:
    try:
        data = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    text = " | ".join(line.strip() for line in data[-lines:] if line.strip())
    return text[-max_chars:]


def update_imu_rate(work: Path, rate_hz: float | None) -> None:
    if rate_hz is None or rate_hz <= 0:
        return
    imu_yaml = work / "imu.yaml"
    if not imu_yaml.is_file():
        return
    text = imu_yaml.read_text(encoding="utf-8")
    text = re.sub(r"(?m)^update_rate:.*$", f"update_rate: {rate_hz:.6f}", text)
    imu_yaml.write_text(text, encoding="utf-8")


def prepare_kalibr_config(work: Path, root: Path) -> None:
    shutil.copy2(root / "target" / "april_6x6.yaml", work / "target.yaml")
    shutil.copy2(root / "config" / "imu_trinet.yaml", work / "imu.yaml")
    kalibr_image_file = root / "config" / "kalibr_image.txt"
    if kalibr_image_file.is_file():
        (work / "kalibr_image.txt").write_text(
            kalibr_image_file.read_text(encoding="utf-8").strip() + "\n",
            encoding="utf-8",
        )


def export_to_rosbag(
    stem: Path,
    work: Path,
    stereo: bool,
    cam_fps: float,
    max_gyro: float | None,
    root: Path,
    *,
    timeout: int = 1800,
    on_tick=None,
    cancel_check=None,
) -> tuple[int, bool, float | None, Path]:
    bag_path = work / "rec.bag"
    log_path = work / "bag.log"
    env = os.environ.copy()
    cmd = [
        sys.executable,
        str(root / "scripts" / "trinet_to_rosbag.py"),
        "--input",
        str(stem),
        "--output",
        str(bag_path),
        "--cam-fps",
        str(cam_fps),
    ]
    if stereo:
        cmd.append("--stereo")
    if max_gyro is not None:
        cmd += ["--max-gyro", str(max_gyro)]
    rc, timed_out = run_process(
        cmd,
        log_path,
        cwd=root,
        env=env,
        timeout=timeout,
        on_tick=on_tick,
        cancel_check=cancel_check,
    )
    rate = None
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
        match = re.search(r"imu_rate_hz=([0-9.]+)", text)
        if match:
            rate = float(match.group(1))
    except OSError:
        pass
    return rc, timed_out, rate, log_path


KALIBR_SCRIPT = r"""#!/usr/bin/env bash
# No usar `set -u`: los setup.bash de ROS/Kalibr referencian variables opcionales
# y abortan el script antes de lanzar Kalibr.
set -o pipefail

if [ -f /opt/ros/kinetic/setup.bash ]; then
  source /opt/ros/kinetic/setup.bash
else
  source /opt/ros/*/setup.bash
fi
source /kalibr_workspace/devel/setup.bash
export MPLBACKEND=Agg
export KALIBR_PROCS="${KALIBR_PROCS:-3}"

KAL=/kalibr_workspace/src/Kalibr/aslam_offline_calibration/kalibr/python

# Parche 1: Kalibr trata una sola cámara como grafo desconectado; permitirlo.
if [ -f "$KAL/kalibr_calibrate_cameras" ]; then
  sed -i 's/if not graph.isGraphConnected():/if len(cameraList)>1 and not graph.isGraphConnected():/' "$KAL/kalibr_calibrate_cameras"
  grep -q 'len(cameraList)>1 and not graph.isGraphConnected' "$KAL/kalibr_calibrate_cameras" || {
    echo "PATCH FAILED: kalibr_calibrate_cameras"; exit 3;
  }
fi

# Parche 2: limitar los procesos de extracción de esquinas (Kalibr ignora cpus del contenedor).
if [ -f "$KAL/kalibr_common/TargetExtractor.py" ]; then
  sed -i -E "s/numProcesses = .*/numProcesses = ${KALIBR_PROCS}/" "$KAL/kalibr_common/TargetExtractor.py"
  grep -q "numProcesses = ${KALIBR_PROCS}" "$KAL/kalibr_common/TargetExtractor.py" || {
    echo "PATCH FAILED: TargetExtractor.py"; exit 3;
  }
fi

cd "$(dirname "$0")"

ROSCORE_PID=""
cleanup() {
  if [ -n "${ROSCORE_PID}" ]; then
    kill "$ROSCORE_PID" 2>/dev/null || true
    wait "$ROSCORE_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT

if command -v roscore >/dev/null 2>&1; then
  roscore > roscore.log 2>&1 &
  ROSCORE_PID=$!
  sleep 4
fi

if [ "${SKIP_CAMERAS:-0}" != "1" ]; then
  kalibr_calibrate_cameras \
    --bag rec.bag \
    --topics ${TOPICS} \
    --models ${MODELS} \
    --target target.yaml \
    --dont-show-report > cams.log 2>&1
  CAM_RC=$?
  echo "kalibr_calibrate_cameras exit ${CAM_RC}"
fi

if [ ! -f camchain-rec.yaml ]; then
  exit 1
fi

kalibr_calibrate_imu_camera \
  --bag rec.bag \
  --cam camchain-rec.yaml \
  --imu imu.yaml \
  --target target.yaml \
  --dont-show-report ${IMUCAM_ARGS} > imucam.log 2>&1
IMU_RC=$?
echo "kalibr_calibrate_imu_camera exit ${IMU_RC}"

if [ ! -f camchain-imucam-rec.yaml ]; then
  exit 2
fi
exit 0
"""


def run_kalibr(
    work: Path,
    stereo: bool,
    *,
    timeout: int = DEFAULT_TIMEOUT,
    on_tick=None,
    cancel_check=None,
    kalibr_procs: str | None = None,
    skip_cameras: bool = False,
    keep_bag: bool = False,
) -> tuple[int, bool, Path]:
    script = work / "run_kalibr.sh"
    topics = "/cam0/image_raw /cam1/image_raw" if stereo else "/cam0/image_raw"
    models = "pinhole-equi pinhole-equi" if stereo else "pinhole-equi"
    script.write_text(KALIBR_SCRIPT, encoding="utf-8", newline="\n")
    env = os.environ.copy()
    env.update(
        {
            "TOPICS": topics,
            "MODELS": models,
            "SKIP_CAMERAS": "1" if skip_cameras else "0",
            "KALIBR_PROCS": str(kalibr_procs or os.environ.get("KALIBR_PROCS", "3")),
            "IMUCAM_ARGS": os.environ.get("KALIBR_IMUCAM_ARGS", "--timeoffset-padding 0.1"),
            "MPLBACKEND": "Agg",
        }
    )
    log_path = work / ("kalibr_refit.log" if skip_cameras else "kalibr.log")
    rc, timed_out = run_process(
        [_resolve_bash(), str(script)],
        log_path,
        cwd=work,
        env=env,
        timeout=timeout,
        on_tick=on_tick,
        cancel_check=cancel_check,
    )
    if not keep_bag:
        try:
            (work / "rec.bag").unlink(missing_ok=True)
        except OSError:
            pass
    return rc, timed_out, log_path


def refit_mono_and_imu(
    work: Path,
    video: Path,
    root: Path,
    *,
    coeffs: int = 2,
    step: int = 15,
    timeout: int = DEFAULT_TIMEOUT,
    on_tick=None,
    cancel_check=None,
    kalibr_procs: str | None = None,
) -> tuple[bool, Path, float, str]:
    """Reajusta intrínsecos mono con menos coeficientes y reejecuta solo la etapa cámara-IMU.

    Usa scripts/refit_intrinsics.py del repo de calibración con el camchain de
    Kalibr como semilla. La puerta de calidad sigue siendo calibration_qa.py;
    esta función solo deja un camchain-imucam-rec.yaml nuevo si el refit pudo
    completar la etapa cámara-IMU.
    """
    started = time.monotonic()
    refit_script = root / "scripts" / "refit_intrinsics.py"
    refit_yaml = work / "camchain-refit.yaml"
    refit_log = work / "refit.log"
    seed_chain = work / "camchain-rec.yaml"

    def fail(log_path: Path, message: str) -> tuple[bool, Path, float, str]:
        return False, log_path, time.monotonic() - started, message

    if not refit_script.is_file():
        return fail(refit_log, "falta scripts/refit_intrinsics.py")
    if not video.is_file():
        return fail(refit_log, f"falta video para refit: {video}")
    if not seed_chain.is_file():
        return fail(refit_log, "falta camchain-rec.yaml de Kalibr para refit")

    try:
        refit_yaml.unlink(missing_ok=True)
    except OSError:
        pass

    cmd = [
        sys.executable,
        str(refit_script),
        str(video),
        "--seed",
        f"{seed_chain}:cam0",
        "--coeffs",
        str(coeffs),
        "--step",
        str(step),
        "--output",
        str(refit_yaml),
    ]
    rc, timed_out = run_process(
        cmd,
        refit_log,
        cwd=root,
        timeout=timeout,
        on_tick=on_tick,
        cancel_check=cancel_check,
    )
    if rc != 0 or timed_out or not refit_yaml.is_file():
        detail = tail_text(refit_log, 12, 500)
        return fail(refit_log, f"refit_intrinsics rc={rc} timeout={timed_out}" + (f": {detail}" if detail else ""))

    try:
        shutil.copy2(seed_chain, work / "camchain-rec.orig.yaml")
        shutil.copy2(refit_yaml, seed_chain)
    except OSError as exc:
        return fail(refit_log, f"no se pudo preparar camchain refit: {exc}")

    # Borrar las salidas de la primera etapa cámara-IMU para no confundir un
    # fallo del rerun con el resultado viejo.
    for name in ("camchain-imucam-rec.yaml", "results-imucam-rec.txt", "imucam.log"):
        try:
            (work / name).unlink(missing_ok=True)
        except OSError:
            pass

    rc2, timed_out2, log2 = run_kalibr(
        work,
        False,
        timeout=timeout,
        on_tick=on_tick,
        cancel_check=cancel_check,
        kalibr_procs=kalibr_procs,
        skip_cameras=True,
        keep_bag=True,
    )
    if rc2 != 0 or timed_out2 or not (work / "camchain-imucam-rec.yaml").is_file():
        try:
            shutil.copy2(work / "camchain-rec.orig.yaml", seed_chain)
        except OSError:
            pass
        detail = tail_text(work / "imucam.log", 12, 500) or tail_text(log2, 12, 500)
        return fail(
            log2,
            f"kalibr_imu_post_refit rc={rc2} timeout={timed_out2}" + (f": {detail}" if detail else ""),
        )

    return True, refit_log, time.monotonic() - started, ""


def kalibr_failure_reason(work: Path, rc: int, timed_out: bool) -> str:
    if timed_out:
        tail = tail_text(work / "cams.log", 8, 400) or tail_text(work / "kalibr.log", 8, 400)
        return "kalibr_timeout" + (f": {tail}" if tail else "")
    if not (work / "camchain-rec.yaml").is_file():
        tail = tail_text(work / "cams.log", 12, 500) or tail_text(work / "kalibr.log", 12, 500)
        return "kalibr_camaras_fallo" + (f": {tail}" if tail else f" (rc={rc})")
    tail = tail_text(work / "imucam.log", 12, 500) or tail_text(work / "kalibr.log", 12, 500)
    return "kalibr_imu_camara_fallo" + (f": {tail}" if tail else f" (rc={rc})")


def probe_coverage(
    video: Path,
    step: int,
    work: Path,
    label: str,
    root: Path,
    *,
    timeout: int = 1800,
    on_tick=None,
    cancel_check=None,
) -> dict:
    out_path = work / f"coverage_{label}.json"
    log_path = work / f"coverage_{label}.log"
    env = os.environ.copy()
    env["CALIBRATION_REPO_ROOT"] = str(root)
    cmd = [
        sys.executable,
        str(Path(__file__).resolve().parent / "coverage_probe.py"),
        "--video",
        str(video),
        "--step",
        str(step),
        "--output",
        str(out_path),
    ]
    rc, timed_out = run_process(
        cmd,
        log_path,
        env=env,
        timeout=timeout,
        on_tick=on_tick,
        cancel_check=cancel_check,
    )
    if rc != 0 or timed_out or not out_path.is_file():
        reason = "timeout" if timed_out else f"rc={rc}"
        raise RuntimeError(f"coverage_probe {label} falló ({reason}): {tail_text(log_path, 10, 500)}")
    import json

    return json.loads(out_path.read_text(encoding="utf-8"))
