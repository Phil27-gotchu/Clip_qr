package main

import (
	"bufio"
	"bytes"
	"encoding/binary"
	"errors"
	"testing"
	"time"
)

type errWriter struct{}

func (errWriter) Write([]byte) (int, error) {
	return 0, errors.New("broken pipe")
}

func TestWaitGatherDone(t *testing.T) {
	done := make(chan struct{})
	close(done)
	if !waitGather(done, 50*time.Millisecond) {
		t.Fatal("expected waitGather to return true when done is closed")
	}
}

func TestWaitGatherTimeout(t *testing.T) {
	done := make(chan struct{})
	if waitGather(done, 20*time.Millisecond) {
		t.Fatal("expected waitGather to return false on timeout")
	}
}

func TestWriteFrameToPropagatesError(t *testing.T) {
	w := bufio.NewWriterSize(errWriter{}, 16)
	if err := writeFrameTo(w, frameControl, []byte(`{"op":"ping"}`)); err == nil {
		t.Fatal("expected writeFrameTo to return an error on broken writer")
	}
}

func TestReadFrameRejectsOversize(t *testing.T) {
	var buf bytes.Buffer
	var hdr [5]byte
	hdr[0] = frameBinary
	binary.BigEndian.PutUint32(hdr[1:], maxBinaryBytes+1)
	buf.Write(hdr[:])
	if _, _, err := readFrame(bufio.NewReader(&buf)); err == nil {
		t.Fatal("expected readFrame to reject oversized binary frame")
	}
}
