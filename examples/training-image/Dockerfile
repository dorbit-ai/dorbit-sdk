# The Dorbit base includes SSH and an unprivileged job account.
ARG DORBIT_BASE=dorbitai/run-base:pytorch-2.8.0-cu128-r1@sha256:e26ed504ac8638ac2fe8d0283ddf998b7c1c68742aacf01dd801c4a4aae81ae7
FROM ${DORBIT_BASE}

# Add OS dependencies here if needed.
# RUN apt-get update && apt-get install -y --no-install-recommends libsndfile1 && rm -rf /var/lib/apt/lists/*

# Put your Python dependencies in requirements.txt.
RUN --mount=type=bind,source=requirements.txt,target=/tmp/requirements.txt \
    /opt/conda/bin/python3 -m pip install --no-cache-dir -r /tmp/requirements.txt

# Keep the inherited entrypoint and user. Check the runtime after customization.
RUN --mount=type=bind,source=verify.py,target=/tmp/verify.py \
    /opt/conda/bin/python3 /tmp/verify.py
