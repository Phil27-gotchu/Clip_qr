#!/bin/sh
set -eu
export GOTOOLCHAIN=auto
go version
go mod verify
CGO_ENABLED=0 GOOS=windows GOARCH=amd64 go build -trimpath -ldflags="-s -w" -o /out/clipqr-rtc.exe .
go version -m /out/clipqr-rtc.exe
ls -lh /out/clipqr-rtc.exe
