# Один образ на всі MCP-сервери; програму обирає command у маніфесті.
# Збірка крос-компіляцією на платформі збирача, тож arm64 не потребує емуляції.
FROM --platform=$BUILDPLATFORM golang:1.27.5-trixie@sha256:9e90ede802d84ae4c908cea5ebd9751386bd5c925d94e51c45b38844341e4e50 AS build

WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY cmd ./cmd
COPY internal ./internal

ARG TARGETOS TARGETARCH
RUN CGO_ENABLED=0 GOOS="$TARGETOS" GOARCH="$TARGETARCH" go build -trimpath -ldflags="-s -w" -o /out/ ./cmd/...

# Distroless static містить кореневі сертифікати для ключів видавця токенів.
FROM gcr.io/distroless/static-debian13:nonroot@sha256:8ce6dd87e9823c5b48dcfb2c8604714ccb351ce59607327bcc4957448da279b5

COPY --from=build /out/ /usr/local/bin/

# UID числом, щоб Kubernetes міг перевірити runAsNonRoot.
USER 65532:65532
EXPOSE 8080
