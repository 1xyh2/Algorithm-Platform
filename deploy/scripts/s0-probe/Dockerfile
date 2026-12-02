ARG BUILDER_IMAGE=algorithm-platform-judge-sandbox:s0
FROM ${BUILDER_IMAGE} AS builder

WORKDIR /src
COPY go.mod go.sum ./
RUN /usr/local/go/bin/go mod download

COPY main.go ./
RUN CGO_ENABLED=0 /usr/local/go/bin/go build -o /out/s0-probe .

FROM scratch
COPY --from=builder /out/s0-probe /s0-probe
ENTRYPOINT ["/s0-probe"]
