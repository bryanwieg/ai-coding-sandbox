package main

import (
	"bytes"
	"strings"
	"testing"
	"time"
)

func TestParseJoin(t *testing.T) {
	for _, tt := range []struct{ line, want string }{
		{"join " + strings.Repeat("a", 32), strings.Repeat("a", 32)},
		{"join Codex", ""},
		{"join 1agent", ""},
		{"join " + strings.Repeat("a", 33), ""},
	} {
		t.Run(tt.line, func(t *testing.T) {
			got, err := parseJoin(tt.line)
			if got != tt.want || (err != nil) != (tt.want == "") {
				t.Errorf("parseJoin(%q) = %q, %v", tt.line, got, err)
			}
		})
	}
}

func TestStatusFormat(t *testing.T) {
	s := status{state: stateStarting, joinable: true, remaining: 5001 * time.Millisecond}
	const want = "state=starting\njoinable=yes\nremaining=6\nagents=\nservices=\n"
	if got := s.format(); got != want {
		t.Errorf("format() = %q, want %q", got, want)
	}
}

func TestUsage(t *testing.T) {
	const want = "sandbox-lifecycle: usage: sandbox-lifecycle serve | run NAME -- COMMAND [ARGS...] | ready | status | stop\n"
	var stdout, stderr bytes.Buffer
	if code := dispatch(nil, &stdout, &stderr); code != 2 || stdout.Len() != 0 || stderr.String() != want {
		t.Errorf("dispatch(nil) returned %d, stdout %q, stderr %q", code, &stdout, &stderr)
	}
}
