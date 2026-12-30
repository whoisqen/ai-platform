# Cross-compiled on the builder platform, so arm64 needs no emulation.
FROM --platform=$BUILDPLATFORM golang:1.27.5-trixie@sha256:9e90ede802d84ae4c908cea5ebd9751386bd5c925d94e51c45b38844341e4e50 AS build

WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY cmd ./cmd
COPY internal ./internal

ARG TARGETOS TARGETARCH
RUN CGO_ENABLED=0 GOOS="$TARGETOS" GOARCH="$TARGETARCH" go build -trimpath -ldflags="-s -w" -o /out/indexer ./cmd

# Git sources run the git command; this image has it with HTTPS support and root certificates.
FROM cgr.dev/chainguard/git:latest@sha256:0119345983a7edeeeb397f1304d6d45c10408de06d984797d86536b1b895ee92

COPY --from=build /out/indexer /usr/local/bin/indexer

# Numeric UID so that Kubernetes can verify runAsNonRoot.
USER 65532:65532
ENTRYPOINT ["/usr/local/bin/indexer"]
