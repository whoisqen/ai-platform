# Cross-compiled on the builder platform, so arm64 needs no emulation.
FROM --platform=$BUILDPLATFORM golang:1.27.5-trixie@sha256:9e90ede802d84ae4c908cea5ebd9751386bd5c925d94e51c45b38844341e4e50 AS build

WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY cmd ./cmd
COPY internal ./internal

ARG TARGETOS TARGETARCH
RUN CGO_ENABLED=0 GOOS="$TARGETOS" GOARCH="$TARGETARCH" go build -trimpath -ldflags="-s -w" -o /out/nebius-autoscaler ./cmd

# Distroless static ships the root certificates needed for the Nebius API.
FROM gcr.io/distroless/static-debian13:nonroot@sha256:8ce6dd87e9823c5b48dcfb2c8604714ccb351ce59607327bcc4957448da279b5

COPY --from=build /out/nebius-autoscaler /usr/local/bin/nebius-autoscaler

# Numeric UID so that Kubernetes can verify runAsNonRoot.
USER 65532:65532
EXPOSE 8086
ENTRYPOINT ["/usr/local/bin/nebius-autoscaler"]
