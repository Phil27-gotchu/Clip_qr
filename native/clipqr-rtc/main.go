package main

import (
	"bufio"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"os"
	"sync"
	"sync/atomic"
	"time"

	"github.com/pion/webrtc/v4"
)

const (
	frameControl byte = 0x01
	frameText    byte = 0x02
	frameBinary  byte = 0x03

	maxTextBytes    = 512 * 1024
	maxBinaryBytes  = 16 * 1024
	maxControlBytes = 256 * 1024
	ioBufSize       = 256 * 1024
	sctpRecvBufSize = 4 * 1024 * 1024
)

type controlMsg struct {
	Op         string `json:"op"`
	Address    string `json:"address,omitempty"`
	Prefix     int    `json:"prefix,omitempty"`
	Label      string `json:"label,omitempty"`
	SDP        string `json:"sdp,omitempty"`
	State      string `json:"state,omitempty"`
	Diagnostic string `json:"diagnostic,omitempty"`
	Local      string `json:"local,omitempty"`
	Remote     string `json:"remote,omitempty"`
	Message    string `json:"message,omitempty"`
}

var (
	outMu         sync.Mutex
	outW          = bufio.NewWriterSize(os.Stdout, ioBufSize)
	outBroken     atomic.Bool
	outFlushTimer *time.Timer
	gatherTimeout = 15 * time.Second
)

const binaryFlushThreshold = 64 * 1024

func waitGather(done <-chan struct{}, timeout time.Duration) bool {
	timer := time.NewTimer(timeout)
	defer timer.Stop()
	select {
	case <-done:
		return true
	case <-timer.C:
		return false
	}
}

func writeFrameTo(w *bufio.Writer, kind byte, payload []byte) error {
	var hdr [5]byte
	hdr[0] = kind
	binary.BigEndian.PutUint32(hdr[1:], uint32(len(payload)))
	if _, err := w.Write(hdr[:]); err != nil {
		return err
	}
	if len(payload) > 0 {
		if _, err := w.Write(payload); err != nil {
			return err
		}
	}
	if kind != frameBinary || w.Buffered() >= binaryFlushThreshold {
		return w.Flush()
	}
	return nil
}

func scheduleFlushLocked() {
	if outFlushTimer != nil {
		return
	}
	var t *time.Timer
	t = time.AfterFunc(time.Millisecond, func() {
		outMu.Lock()
		defer outMu.Unlock()
		if outFlushTimer != t {
			return
		}
		outFlushTimer = nil
		if outBroken.Load() || outW.Buffered() == 0 {
			return
		}
		if err := outW.Flush(); err != nil {
			outBroken.Store(true)
		}
	})
	outFlushTimer = t
}

func flushOut() {
	outMu.Lock()
	defer outMu.Unlock()
	if outFlushTimer != nil {
		outFlushTimer.Stop()
		outFlushTimer = nil
	}
	if !outBroken.Load() && outW.Buffered() > 0 {
		if err := outW.Flush(); err != nil {
			outBroken.Store(true)
		}
	}
}

func writeFrame(kind byte, payload []byte) error {
	outMu.Lock()
	defer outMu.Unlock()
	if outBroken.Load() {
		return io.ErrClosedPipe
	}
	if err := writeFrameTo(outW, kind, payload); err != nil {
		outBroken.Store(true)
		return err
	}
	if kind == frameBinary && outW.Buffered() > 0 {
		scheduleFlushLocked()
	} else if outFlushTimer != nil {
		outFlushTimer.Stop()
		outFlushTimer = nil
	}
	return nil
}

func emitControl(msg controlMsg) {
	data, err := json.Marshal(msg)
	if err != nil {
		return
	}
	if err := writeFrame(frameControl, data); err != nil {
		outBroken.Store(true)
	}
}

func readFrame(r *bufio.Reader) (byte, []byte, error) {
	var hdr [5]byte
	if _, err := io.ReadFull(r, hdr[:]); err != nil {
		return 0, nil, err
	}
	kind := hdr[0]
	n := binary.BigEndian.Uint32(hdr[1:])
	switch kind {
	case frameControl:
		if n > maxControlBytes {
			return 0, nil, fmt.Errorf("control frame too large: %d", n)
		}
	case frameText:
		if n > maxTextBytes {
			return 0, nil, fmt.Errorf("text frame too large: %d", n)
		}
	case frameBinary:
		if n > maxBinaryBytes {
			return 0, nil, fmt.Errorf("binary frame too large: %d", n)
		}
	default:
		return 0, nil, fmt.Errorf("unknown frame type: %d", kind)
	}
	buf := make([]byte, n)
	if n > 0 {
		if _, err := io.ReadFull(r, buf); err != nil {
			return 0, nil, err
		}
	}
	return kind, buf, nil
}

func main() {
	inR := bufio.NewReaderSize(os.Stdin, ioBufSize)

	var (
		mu      sync.Mutex
		pc      *webrtc.PeerConnection
		dc      *webrtc.DataChannel
		localIP net.IP
		subnet  *net.IPNet
		closed  bool
	)

	closeAll := func() {
		mu.Lock()
		if closed {
			mu.Unlock()
			return
		}
		closed = true
		p := pc
		mu.Unlock()
		if p != nil {
			_ = p.Close()
		}
	}
	defer flushOut()
	defer closeAll()

	verifyPair := func(p *webrtc.PeerConnection) (string, string, bool) {
		if p == nil || p.SCTP() == nil || p.SCTP().Transport() == nil {
			return "", "", false
		}
		ice := p.SCTP().Transport().ICETransport()
		if ice == nil {
			return "", "", false
		}
		pair, err := ice.GetSelectedCandidatePair()
		if err != nil || pair == nil || pair.Local == nil || pair.Remote == nil {
			return "", "", false
		}
		lip := net.ParseIP(pair.Local.Address)
		rip := net.ParseIP(pair.Remote.Address)
		if lip == nil || rip == nil || lip.To4() == nil || rip.To4() == nil {
			return pair.Local.Address, pair.Remote.Address, false
		}
		ok := lip.To4().Equal(localIP) && subnet.Contains(rip.To4())
		return pair.Local.Address, pair.Remote.Address, ok
	}

	for {
		kind, payload, err := readFrame(inR)
		if err != nil {
			return
		}
		switch kind {
		case frameControl:
			var msg controlMsg
			if err := json.Unmarshal(payload, &msg); err != nil {
				emitControl(controlMsg{Op: "error", Message: "invalid control json"})
				continue
			}
			switch msg.Op {
			case "init":
				mu.Lock()
				if pc != nil {
					mu.Unlock()
					emitControl(controlMsg{Op: "error", Message: "already initialized"})
					continue
				}
				ip := net.ParseIP(msg.Address)
				if ip == nil || ip.To4() == nil || msg.Prefix < 1 || msg.Prefix > 32 {
					mu.Unlock()
					emitControl(controlMsg{Op: "error", Message: "invalid address or prefix"})
					continue
				}
				localIP = ip.To4()
				_, parsedNet, err := net.ParseCIDR(fmt.Sprintf("%s/%d", localIP.String(), msg.Prefix))
				if err != nil {
					mu.Unlock()
					emitControl(controlMsg{Op: "error", Message: "invalid subnet"})
					continue
				}
				subnet = parsedNet
				label := msg.Label
				if label == "" {
					label = "clipqr-v2"
				}
				mu.Unlock()

				var se webrtc.SettingEngine
				se.SetNetworkTypes([]webrtc.NetworkType{webrtc.NetworkTypeUDP4})
				se.SetIPFilter(func(candidateIP net.IP) bool {
					ip4 := candidateIP.To4()
					return ip4 != nil && ip4.Equal(localIP)
				})
				se.SetIncludeLoopbackCandidate(localIP.IsLoopback())
				se.SetSCTPMaxReceiveBufferSize(sctpRecvBufSize)

				api := webrtc.NewAPI(webrtc.WithSettingEngine(se))
				peer, err := api.NewPeerConnection(webrtc.Configuration{ICEServers: nil})
				if err != nil {
					emitControl(controlMsg{Op: "error", Message: err.Error()})
					continue
				}
				ordered := true
				ch, err := peer.CreateDataChannel(label, &webrtc.DataChannelInit{Ordered: &ordered})
				if err != nil {
					_ = peer.Close()
					emitControl(controlMsg{Op: "error", Message: err.Error()})
					continue
				}

				mu.Lock()
				pc = peer
				dc = ch
				mu.Unlock()

				ch.OnOpen(func() {
					local, remote, ok := verifyPair(peer)
					if !ok {
						emitControl(controlMsg{
							Op:         "state",
							State:      "failed",
							Diagnostic: "off_subnet",
							Local:      local,
							Remote:     remote,
						})
						closeAll()
						return
					}
					emitControl(controlMsg{
						Op:     "state",
						State:  "open",
						Local:  local,
						Remote: remote,
					})
				})

				ch.OnClose(func() {
					emitControl(controlMsg{Op: "state", State: "closed"})
				})

				ch.OnMessage(func(m webrtc.DataChannelMessage) {
					if m.IsString {
						if len(m.Data) > maxTextBytes {
							emitControl(controlMsg{Op: "state", State: "failed", Diagnostic: "oversized"})
							closeAll()
							return
						}
						if err := writeFrame(frameText, m.Data); err != nil {
							closeAll()
							return
						}
					} else {
						if len(m.Data) > maxBinaryBytes {
							emitControl(controlMsg{Op: "state", State: "failed", Diagnostic: "oversized"})
							closeAll()
							return
						}
						if err := writeFrame(frameBinary, m.Data); err != nil {
							closeAll()
							return
						}
					}
				})

				peer.OnConnectionStateChange(func(state webrtc.PeerConnectionState) {
					switch state {
					case webrtc.PeerConnectionStateDisconnected:
						emitControl(controlMsg{Op: "state", State: "disconnected"})
					case webrtc.PeerConnectionStateFailed:
						emitControl(controlMsg{Op: "state", State: "failed", Diagnostic: "ice_failed"})
					case webrtc.PeerConnectionStateClosed:
						emitControl(controlMsg{Op: "state", State: "closed"})
					}
				})

				offer, err := peer.CreateOffer(nil)
				if err != nil {
					emitControl(controlMsg{Op: "error", Message: err.Error()})
					closeAll()
					continue
				}
				gatherDone := webrtc.GatheringCompletePromise(peer)
				if err := peer.SetLocalDescription(offer); err != nil {
					emitControl(controlMsg{Op: "error", Message: err.Error()})
					closeAll()
					continue
				}
				if !waitGather(gatherDone, gatherTimeout) {
					emitControl(controlMsg{Op: "error", Message: "ice gathering timed out"})
					closeAll()
					continue
				}
				ld := peer.LocalDescription()
				if ld == nil {
					emitControl(controlMsg{Op: "error", Message: "missing local description"})
					closeAll()
					continue
				}
				emitControl(controlMsg{Op: "offer", SDP: ld.SDP})

			case "answer":
				mu.Lock()
				peer := pc
				mu.Unlock()
				if peer == nil {
					emitControl(controlMsg{Op: "error", Message: "not initialized"})
					continue
				}
				if err := peer.SetRemoteDescription(webrtc.SessionDescription{
					Type: webrtc.SDPTypeAnswer,
					SDP:  msg.SDP,
				}); err != nil {
					emitControl(controlMsg{Op: "error", Message: err.Error()})
					continue
				}
				emitControl(controlMsg{Op: "answer_ok"})

			case "close":
				closeAll()
				return
			}

		case frameText:
			mu.Lock()
			ch := dc
			mu.Unlock()
			if ch != nil && ch.ReadyState() == webrtc.DataChannelStateOpen {
				if err := ch.SendText(string(payload)); err != nil {
					emitControl(controlMsg{Op: "state", State: "failed", Diagnostic: "send_failed"})
					closeAll()
				}
			}

		case frameBinary:
			mu.Lock()
			ch := dc
			mu.Unlock()
			if ch != nil && ch.ReadyState() == webrtc.DataChannelStateOpen {
				if err := ch.Send(payload); err != nil {
					emitControl(controlMsg{Op: "state", State: "failed", Diagnostic: "send_failed"})
					closeAll()
				}
			}
		}
	}
}
