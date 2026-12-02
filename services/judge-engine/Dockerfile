ARG BUILDER_IMAGE=golang:1.26-bookworm
FROM ${BUILDER_IMAGE} AS builder

WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download

COPY cmd ./cmd
COPY internal ./internal
RUN CGO_ENABLED=0 GOOS=linux go build -trimpath -ldflags="-s -w" -o /out/judge-engine ./cmd/judge-engine

RUN mkdir -p /rootfs/tmp /rootfs/data/testcases /rootfs/data/staging /staging-empty && \
    chmod 0755 /rootfs/tmp /rootfs/data /rootfs/data/testcases && \
    chmod 0775 /rootfs/data/staging /staging-empty && \
    chown -R 65532:65532 /rootfs/tmp /rootfs/data /staging-empty

FROM scratch
COPY --from=builder /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/
COPY --from=builder --chown=65532:65532 /rootfs /
COPY --from=builder --chown=65532:65532 /staging-empty /data/staging
COPY --from=builder /out/judge-engine /judge-engine

USER 65532:65532
ENTRYPOINT ["/judge-engine"]
