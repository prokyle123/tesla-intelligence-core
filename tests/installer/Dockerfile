FROM debian:trixie
ENV DEBIAN_FRONTEND=noninteractive container=docker
RUN apt-get update && apt-get install -y --no-install-recommends \
  ca-certificates curl expect git openssl openssh-server sudo systemd-sysv \
  iproute2 mosquitto mosquitto-clients python3 python3-venv python3-pip python3-dev \
  build-essential python3-numpy python3-sklearn python3-flask python3-paho-mqtt \
  python3-joblib python3-torch python3-waitress \
 && useradd -m -s /bin/bash preview \
 && printf 'preview ALL=(ALL) NOPASSWD: ALL\n' >/etc/sudoers.d/preview \
 && rm -rf /var/lib/apt/lists/*
CMD ["/sbin/init"]
