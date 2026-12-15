# calibration-worker

Imagen base para el worker de calibración de cámaras Trinet en Pulsar:

- **Kalibr + ROS Kinetic** (imagen `stereolabs/kalibr` fijada por digest `sha256:84a643...f5b01`)
- **Python 3.11** portable, instalado en `/opt/python` (la imagen Kalibr es Ubuntu 16.04 y trae Python antiguo)
- **pulsar-workersdk** instalado desde `nurvai-ai/pulsar-sdk` en commit fijo
- Dependencias de calibración: `numpy`, `pyyaml`, `jsonschema`, `av`, `rosbags`, `opencv-python-headless`
- Parche de Kalibr para permitir calibración mono (grafo de una sola cámara)

## Build

El repo `nurvai-ai/pulsar-sdk` es privado: el token de GitHub se pasa como BuildKit secret y no queda dentro de la imagen.

```bash
printf '%s' "$GITHUB_TOKEN" > /tmp/github_token.txt
DOCKER_BUILDKIT=1 docker build \
  --secret id=github_token,src=/tmp/github_token.txt \
  --build-arg BUILD_ID=$(git rev-parse --short HEAD) \
  -t calibration-worker:latest .
rm -f /tmp/github_token.txt
```

El token solo necesita permiso de lectura sobre `nurvai-ai/pulsar-sdk`.

## Verificar la imagen

```bash
docker run --rm calibration-worker:latest bash -lc '\
  python3 --version && \
  python3 -c "import pulsar_workersdk; print(pulsar_workersdk.__name__)" && \
  source /opt/ros/kinetic/setup.bash && \
  source /kalibr_workspace/devel/setup.bash && \
  command -v kalibr_calibrate_cameras && \
  command -v kalibr_calibrate_imu_camera'
```

## Variables de build opcionales

- `PYTHON_STANDALONE_URL` / `PYTHON_STANDALONE_SHA256`: URL y checksum de Python portable (por defecto Python 3.11.18).
- `PULSAR_SDK_REPO` / `PULSAR_SDK_REF`: repo y commit de `pulsar-sdk` (por defecto `nurvai-ai/pulsar-sdk@f58106a0...`).
- `BUILD_ID`: se hornea como `WORKER_BUILD_ID`.
