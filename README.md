# calibration-worker

Worker de Pulsar **`camera_calibration`** con **Kalibr + ROS Kinetic + Python 3.11 + pulsar-workersdk** encapsulados en una sola imagen (sin Docker-in-Docker).

## Qué hace

Recibe una captura Trinet (`.mp4` + `.imu` + `.vts`, mono o stereo) y ejecuta:

1. Exporta la captura a un rosbag (`scripts/trinet_to_rosbag.py` del repo de calibración).
2. Corre **Kalibr** dentro del mismo contenedor:
   - `kalibr_calibrate_cameras` (intrínsecos; stereo también `T_cam1_cam0`)
   - `kalibr_calibrate_imu_camera` (extrínsecos cámara-IMU y timeshift)
3. Calcula cobertura del AprilGrid (`board_coverage.py`, rejilla 12x7).
4. Convierte a `trinet-mono-calibration/1` o `trinet-stereo-calibration/1` y aplica la puerta de calidad `calibration_qa.py`.
5. Escribe:
   - `calibration_result.json` (siempre): `passed`, `metrics`, `thresholds`, `issues`, `failure_reason`, `quality_tier`, `scope`.
   - `calibration.json` (solo si `passed=true`): la calibración publicable (output `deliverable`).
6. Publica escalares en `metadata.json` de Pulsar: `passed`, `quality_tier`, `scope`, `reprojection_rms_px`, `reprojection_median_px`, `coverage_grid_pct`, `distortion_ok`, `failure_reason`.

La calibración se considera `passed` según `calibration_qa.py` (fuente de verdad). Aparte se calcula `quality_tier`:
- `perfect`: pasa la puerta y además cumple los umbrales estrictos del watcher.
- `review`: pasa la puerta pero no los umbrales estrictos.

## Imagen

- Base: `stereolabs/kalibr@sha256:84a643...f5b01` (ROS Kinetic + Kalibr fijados por digest).
- Python 3.11 portable en `/opt/python` (SHA-256 verificado).
- `pulsar-workersdk` instalado desde `nurvai-ai/pulsar-sdk` en commit fijo.
- Repo de calibración `nurvai-ai/calibration-estimate-camera-kalibr` en commit fijo, instalado en `/opt/calibration`.
- Parche de Kalibr para permitir calibración mono.
- `ENTRYPOINT ["python3", "/app/pulsar_worker.py"]`.

### Build

Los repos `pulsar-sdk` y `calibration-estimate-camera-kalibr` son privados. El token se pasa como BuildKit secret y **no queda dentro de la imagen**:

```bash
printf '%s' "$GITHUB_TOKEN" > /tmp/github_token.txt
DOCKER_BUILDKIT=1 docker build \
  --secret id=github_token,src=/tmp/github_token.txt \
  --build-arg BUILD_ID=$(git rev-parse --short HEAD) \
  -t calibration-worker:latest .
rm -f /tmp/github_token.txt
```

El token necesita permiso de lectura sobre ambos repos.

### Verificar la imagen

```bash
docker run --rm --entrypoint bash calibration-worker:latest -lc '\
  python3 --version && \
  python3 -c "import pulsar_workersdk, av, cv2, rosbags, yaml, jsonschema; print(\"imports OK\")" && \
  source /opt/ros/kinetic/setup.bash && \
  source /kalibr_workspace/devel/setup.bash && \
  command -v kalibr_calibrate_cameras && \
  command -v kalibr_calibrate_imu_camera && \
  test -f /opt/calibration/scripts/trinet_to_rosbag.py && \
  test -f /opt/calibration/calibration_qa.py && \
  echo "Kalibr + calibración OK"'
```

## Conectar a cualquier Pulsar

El worker usa las variables estándar del SDK:

| Variable | Descripción |
|---|---|
| `WORKER_TYPE` | `camera_calibration` (el `code` de `pulsar.json`) |
| `WORKER_PORT` | Puerto donde escucha el worker, ej. `:50052` |
| `WORKER_ADDR` | Dirección que anuncia al orquestador (alcanzable desde el orquestador), ej. `10.0.0.25:50052` |
| `ORCHESTRATOR_ADDR` | `host:puerto` del orquestador de Pulsar, ej. `62.238.100.170:50061` |
| `WORKER_TOKEN` | Solo si el orquestador exige `REQUIRE_WORKER_AUTH=true` |
| `PULSAR_SHARED_VOLUME_ROOT` | `/pulsar/shared` (montar el mismo volumen que Ingest/Egress) |
| `NODE_ID` / `COMPUTE_SOURCE` | Identidad de la réplica y fuente de cómputo (opcionales) |
| `WORKER_MAX_CONCURRENCY` | `1` (Kalibr es pesado; el worker además usa `max_workers=1`) |
| `KALIBR_PROCS` | Procesos internos de extracción de esquinas de Kalibr (default `3`) |
| `KALIBR_TIMEOUT_SEC` | Timeout de Kalibr/export/cobertura (default `3600`) |

Con Docker Compose (copiar `.env.example` a `.env` y editar):

```bash
cp .env.example .env
# editar WORKER_ADDR, ORCHESTRATOR_ADDR, PULSAR_SHARED_VOLUME_HOST_PATH, etc.
docker compose up -d
docker compose logs -f
```

Requisitos en el host:
1. Montar el volumen compartido de Pulsar (`/pulsar/shared`) en el mismo path o configurar `PULSAR_SHARED_VOLUME_HOST_PATH`.
2. El orquestador debe poder alcanzar `WORKER_ADDR:WORKER_PORT`.
3. El worker debe alcanzar `ORCHESTRATOR_ADDR`.
4. En el Pulsar destino debe existir el proceso `camera_calibration` con el contrato de `pulsar.json` (y el pipeline/trigger que apunte a este worker).

En los logs debe aparecer `registered with orchestrator`.

## Contrato `pulsar.json`

- **Inputs**:
  - Mono: `video_path`, `imu_path`, `vts_path`, `metadata_path` (opcional)
  - Stereo: `video_left_path` + `video_right_path`, `imu_path`, `vts_path`, `metadata_path` (opcional)
  - Opciones: `cam_fps` (default 6), `coverage_step` (default 5), `max_gyro`, `device_id`
- **Outputs de archivo**:
  - `calibration_result` (`calibration_result.json`, required)
  - `calibration_json` (`calibration.json`, `deliverable`, solo si pasa)
- **Outputs escalares publicados en metadata**: `passed`, `quality_tier`, `scope`, `reprojection_rms_px`, `reprojection_median_px`, `coverage_grid_pct`, `distortion_ok`, `failure_reason`.

Rutas en B2 al terminar Pulsar (bajo el prefijo de la calibración):
- `_pulsar_out/post/camera_calibration/calibration_result.json`
- `_pulsar_out/deliverables/calibration.json`
- `_pulsar_out/metadata.json` (escalares)
- `_pulsar_out/manifest.json`
