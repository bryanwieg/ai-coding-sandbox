package main

import (
	"bytes"
	"strings"
	"testing"
	"time"
)

func TestStartupFromEnv(t *testing.T) {
	for _, tt := range []struct {
		value string
		want  time.Duration
	}{
		{"", startupWindow},
		{"5", 5 * time.Second},
		{"10", 10 * time.Second},
		{"010", 10 * time.Second},
		{"600", 600 * time.Second},
	} {
		t.Run(tt.value, func(t *testing.T) {
			t.Setenv(startupVariable, tt.value)
			got, err := startupFromEnv()
			if err != nil || got != tt.want {
				t.Errorf("startupFromEnv() = %v, %v, want %v", got, err, tt.want)
			}
		})
	}
}

func TestServeRejectsBadStartupWindow(t *testing.T) {
	for _, value := range []string{"4", "601", "abc", "1.5", "+10", "-5", "70000"} {
		t.Run(value, func(t *testing.T) {
			t.Setenv(startupVariable, value)
			var stdout, stderr bytes.Buffer
			code := dispatch([]string{"serve"}, &stdout, &stderr)
			if code != 1 || !strings.Contains(stderr.String(), startupVariable+" must be a whole number of seconds from 5 to 600") {
				t.Errorf("serve with %q returned %d, stderr %q", value, code, &stderr)
			}
		})
	}
}
