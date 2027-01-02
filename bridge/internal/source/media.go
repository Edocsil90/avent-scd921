package source

import (
	"bytes"
	"errors"
	"time"

	"github.com/bluenviron/gortsplib/v5/pkg/format/rtph264"
	"github.com/bluenviron/mediacommon/v2/pkg/codecs/g711"
	"github.com/bluenviron/mediacommon/v2/pkg/codecs/h264"
	"github.com/pion/rtp"
)

// Payload types of the RTSP stream.
const (
	VideoPayloadType = 96
	AudioPayloadType = 0 // PCMU, by RFC 3551
)

// Sink takes the media. The calls come from one goroutine for each kind.
type Sink interface {
	// Parameters announces the parameter sets of the video when they change.
	Parameters(sps, pps []byte)
	Video(packet *rtp.Packet)
	Audio(packet *rtp.Packet)
}

// Media prepares what the monitor sends for the RTSP clients. It outlives a
// WebRTC session, so that the numbering continues in the next one.
type Media struct {
	sink       Sink
	videoClock clock
	audioClock clock
	encoder    *rtph264.Encoder
	decoder    *rtph264.Decoder
	video      reorder
	audio      reorder
	audioNext  uint16
	damaged    bool
	sps, pps   []byte
	stats      stats
}

// Outcome says what a packet of the video led to.
type Outcome struct {
	// Picture and Keyframe went out to the RTSP clients.
	Picture, Keyframe bool
	// Lost video damages the picture until the monitor sends a keyframe.
	Lost bool
}

// NewMedia returns a Media that writes to a sink.
func NewMedia(sink Sink) *Media {
	epoch := time.Now()
	return &Media{
		sink:       sink,
		videoClock: clock{rate: 90000, epoch: epoch, slew: true},
		audioClock: clock{rate: 8000, epoch: epoch},
	}
}

// Reset starts a new WebRTC session, whose numbers have nothing to do with the
// previous one.
func (m *Media) Reset() error {
	m.video, m.audio, m.damaged = reorder{}, reorder{}, false
	m.videoClock.fresh, m.audioClock.fresh = true, true
	m.decoder = &rtph264.Decoder{PacketizationMode: 1}
	if err := m.decoder.Init(); err != nil {
		return err
	}
	if m.encoder == nil {
		m.encoder = &rtph264.Encoder{PayloadType: VideoPayloadType, PacketizationMode: 1}
		return m.encoder.Init()
	}
	return nil
}

// Video takes a packet of the monitor.
func (m *Media) Video(packet *rtp.Packet, now time.Time) (out Outcome) {
	m.stats.bytes += len(packet.Payload)
	missing := m.video.missing
	ready, gap := m.video.push(packet, now)
	m.stats.lost += m.video.missing - missing
	if gap {
		// What was collected of the frame lacks a piece, and so does what
		// follows until the end of that frame.
		m.decoder = &rtph264.Decoder{PacketizationMode: 1}
		_ = m.decoder.Init()
		m.damaged, out.Lost = true, true
	}
	for _, packet := range ready {
		if m.damaged {
			m.damaged = !packet.Marker
			continue
		}
		if len(packet.Payload) == 0 {
			continue // padding
		}
		unit, timestamp, err := m.decoder.Decode2(packet)
		if err != nil {
			if !errors.Is(err, rtph264.ErrMorePacketsNeeded) {
				out.Lost = true
			}
			continue
		}
		picture, keyframe := m.writeUnit(unit, m.videoClock.stamp(timestamp, now))
		if picture {
			out.Picture = true
			m.stats.picture(now)
		}
		if keyframe {
			out.Keyframe = true
			m.stats.keyframes++
		}
	}
	if out.Lost {
		m.stats.damaged++
	}
	return out
}

// writeUnit sends one frame, with the parameter sets in front of a keyframe.
func (m *Media) writeUnit(unit [][]byte, timestamp uint32) (picture, keyframe bool) {
	var sps, pps []byte
	for _, nalu := range unit {
		switch h264.NALUType(nalu[0] & 0x1F) {
		case h264.NALUTypeSPS:
			sps = nalu
		case h264.NALUTypePPS:
			pps = nalu
		case h264.NALUTypeIDR:
			picture, keyframe = true, true
		case h264.NALUTypeNonIDR, h264.NALUTypeDataPartitionA:
			picture = true
		}
	}
	if sps != nil && pps != nil && !(bytes.Equal(sps, m.sps) && bytes.Equal(pps, m.pps)) {
		m.sps, m.pps = bytes.Clone(sps), bytes.Clone(pps)
		m.sink.Parameters(m.sps, m.pps)
	}
	if keyframe && sps == nil && m.sps != nil {
		unit = append([][]byte{m.sps, m.pps}, unit...)
	}
	packets, err := m.encoder.Encode(unit)
	if err != nil {
		return false, false
	}
	for _, packet := range packets {
		packet.Timestamp = timestamp
		m.sink.Video(packet)
	}
	return picture, keyframe
}

// Audio takes a packet of the monitor, in A-law or in the µ-law of the stream.
func (m *Media) Audio(packet *rtp.Packet, alaw bool, now time.Time) {
	ready, _ := m.audio.push(packet, now)
	for _, packet := range ready {
		if len(packet.Payload) == 0 {
			continue
		}
		payload := packet.Payload
		if alaw {
			var samples g711.Alaw
			samples.Unmarshal(payload)
			converted, err := g711.Mulaw(samples).Marshal()
			if err != nil {
				continue
			}
			payload = converted
		}
		m.sink.Audio(&rtp.Packet{
			Header: rtp.Header{
				Version:        2,
				PayloadType:    AudioPayloadType,
				SequenceNumber: m.audioNext,
				Timestamp:      m.audioClock.stamp(packet.Timestamp, now),
			},
			Payload: payload,
		})
		m.audioNext++
	}
}
