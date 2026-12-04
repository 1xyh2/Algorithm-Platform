FROM mysql:8.0 AS mysql-client

FROM debian:bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive \
    TZ=UTC \
    RESTIC_CACHE_DIR=/tmp/restic-cache

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
      bash \
      ca-certificates \
      jq \
      libssl3 \
      libstdc++6 \
      openssh-client \
      restic \
      tzdata \
      util-linux \
      zlib1g && \
    rm -rf /var/lib/apt/lists/*

COPY --from=mysql-client /usr/bin/mysqldump /usr/local/bin/mysqldump

RUN groupadd --gid 65532 backupuser && \
    useradd --uid 65532 --gid 65532 --home-dir /tmp --no-create-home --shell /usr/sbin/nologin backupuser && \
    mkdir -p /backups /data/testcases /data/assets /tmp/restic-cache && \
    chmod 0755 /backups /data /data/testcases /data/assets /tmp/restic-cache && \
    chown -R 65532:65532 /backups /tmp/restic-cache

COPY run-backup.sh /usr/local/bin/run-backup.sh
RUN chmod 0755 /usr/local/bin/run-backup.sh

USER 65532:65532

ENTRYPOINT ["/usr/local/bin/run-backup.sh"]
