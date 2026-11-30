ARG BASE_IMAGE=nvidia/cuda:12.4.1-base-ubuntu22.04@sha256:0f6bfcbf267e65123bcc2287e2153dedfc0f24772fb5ce84afe16ac4b2fada95
FROM ${BASE_IMAGE}
USER root

RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        bash ca-certificates openssh-client openssh-server python3 python3-cryptography \
        python3-pip python3-venv util-linux \
    && rm -rf /var/lib/apt/lists/* /etc/ssh/ssh_host_* \
    && useradd --create-home --shell /bin/bash --password '*' tenant \
    && install -d -m 0755 /run/sshd
COPY sshd_config /etc/ssh/dorbit_sshd_config
COPY start.py /usr/local/sbin/dorbit-compute-start
ENTRYPOINT ["/usr/bin/python3", "/usr/local/sbin/dorbit-compute-start"]
