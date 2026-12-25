package main

import (
	"testing"
	"time"
)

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
