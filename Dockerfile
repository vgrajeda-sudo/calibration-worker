# syntax=docker/dockerfile:1.7
# Base: ROS + Kalibr fijado por digest (mismo que usa calibration-estimate-camera-kalibr).
FROM stereolabs/kalibr@sha256:84a643dcded8844530e957dc9c37c03f3b06d454e1fc6bad196c7f54f66f5b01 AS base

ENV DEBIAN_FRONTEND=noninteractive

# Python 3.11 portable (glibc 2.17+, compatible con Ubuntu 16.04 del imagen Kalibr).
# El imagen base de Kalibr trae Python 2/ROS Kinetic; el worker usa Python 3.11 moderno.
ARG PYTHON_STANDALONE_URL=https://github.com/astral-sh/python-build-standalone/releases/download/20261211/cpython-3.11.18%2B20261211-x86_64-unknown-linux-gnu-install_only.tar.gz
ARG PYTHON_STANDALONE_SHA256=e038c7241118a5a659c95520bd342a455268e2b4e1c59c0e03ff2dca98177e45

RUN set -eux; \
    if command -v wget >/dev/null 2>&1; then \
        wget -q -O /tmp/python.tar.gz "$PYTHON_STANDALONE_URL" || \
        wget -q --no-check-certificate -O /tmp/python.tar.gz "$PYTHON_STANDALONE_URL"; \
    elif command -v curl >/dev/null 2>&1; then \
        curl -fsSL -o /tmp/python.tar.gz "$PYTHON_STANDALONE_URL"; \
    else \
        echo "ERROR: se requiere wget o curl para descargar Python" >&2; exit 1; \
    fi; \
    echo "${PYTHON_STANDALONE_SHA256}  /tmp/python.tar.gz" | sha256sum -c -; \
    mkdir -p /opt/python; \
    tar -xzf /tmp/python.tar.gz -C /opt/python --strip-components=1; \
    rm -f /tmp/python.tar.gz

ENV PATH="/opt/python/bin:${PATH}"

RUN python3 --version && python3 -m pip --version

# Parche de Kalibr para permitir calibración mono (un solo grafo desconectado).
# Mismos parches que scripts/run_kalibr_calibration.sh del repo de calibración.
RUN set -eux; \
    KAL=/kalibr_workspace/src/Kalibr/aslam_offline_calibration/kalibr/python; \
    sed -i 's/if not graph.isGraphConnected():/if len(cameraList)>1 and not graph.isGraphConnected():/' \
        "$KAL/kalibr_calibrate_cameras"; \
    grep -q 'len(cameraList)>1 and not graph.isGraphConnected' "$KAL/kalibr_calibrate_cameras"; \
    bash -lc 'source /opt/ros/kinetic/setup.bash && source /kalibr_workspace/devel/setup.bash && command -v kalibr_calibrate_cameras && command -v kalibr_calibrate_imu_camera'

WORKDIR /app

COPY requirements.txt ./
COPY scripts/ /app/scripts/

# pulsar-workersdk y el repo de calibración viven en repos privados de nurvai-ai.
# El token se pasa como BuildKit secret (nunca queda horneado en la imagen):
#   DOCKER_BUILDKIT=1 docker build --secret id=github_token,src=token.txt -t calibration-worker .
ARG PULSAR_SDK_REPO=nurvai-ai/pulsar-sdk
ARG PULSAR_SDK_REF=f58106a0b5d958536123631a515c954258f6b642
ARG CALIBRATION_REPO=nurvai-ai/calibration-estimate-camera-kalibr
ARG CALIBRATION_REPO_REF=e698b9c058f143127e5eafa24ec19fc6e3f7fe2a
ENV PULSAR_SDK_REPO=${PULSAR_SDK_REPO}
ENV PULSAR_SDK_REF=${PULSAR_SDK_REF}
ENV CALIBRATION_REPO=${CALIBRATION_REPO}
ENV CALIBRATION_REPO_REF=${CALIBRATION_REPO_REF}

RUN --mount=type=secret,id=github_token,required=true \
    set -eux; \
    python3 -m pip install --no-cache-dir --upgrade pip; \
    python3 -m pip install --no-cache-dir --requirement requirements.txt; \
    python3 /app/scripts/install_pulsar_sdk.py; \
    python3 /app/scripts/install_calibration_repo.py; \
    CALIBRATION_REPO_ROOT=/opt/calibration python3 -c "import sys; sys.path.insert(0, '/opt/calibration'); sys.path.insert(0, '/opt/calibration/scripts'); import calibration_qa, trinet_to_rosbag; import pulsar_workersdk, av, cv2, rosbags, yaml, jsonschema; print('Kalibr + Python + pulsar_workersdk OK')"

ENV CALIBRATION_REPO_ROOT=/opt/calibration

COPY . .

ARG BUILD_ID
ENV WORKER_BUILD_ID=${BUILD_ID}

ENTRYPOINT ["python3", "/app/pulsar_worker.py"]
