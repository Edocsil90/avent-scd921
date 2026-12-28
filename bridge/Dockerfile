# syntax=docker/dockerfile:1
FROM --platform=$BUILDPLATFORM golang:1.27-alpine AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY . .
ARG TARGETOS TARGETARCH TARGETVARIANT BUILD_VERSION=dev
RUN CGO_ENABLED=0 GOOS=$TARGETOS GOARCH=$TARGETARCH GOARM=${TARGETVARIANT#v} \
    go build -trimpath -ldflags="-s -w -X main.version=$BUILD_VERSION" -o /avent-bridge .

FROM scratch
COPY --from=build /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/
COPY --from=build /avent-bridge /avent-bridge
EXPOSE 38554
HEALTHCHECK --interval=30s --timeout=5s --start-period=5s CMD ["/avent-bridge", "healthcheck"]
ENTRYPOINT ["/avent-bridge"]
