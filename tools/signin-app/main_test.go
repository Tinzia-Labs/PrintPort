package main

import (
	"encoding/base64"
	"testing"
)

func st(origin string) string {
	return "abcdefghijklmnopqrstuvwxyz012345." + base64.RawURLEncoding.EncodeToString([]byte(origin))
}

func TestOriginFromState(t *testing.T) {
	ok := map[string]string{
		"https://printport.example.com":  "https://printport.example.com",
		"https://printport.example.com/": "https://printport.example.com",
		"http://192.168.20.50:8006": "http://192.168.20.50:8006",
		"http://localhost:18120":    "http://localhost:18120",
	}
	for in, want := range ok {
		got, err := originFromState(st(in))
		if err != nil || got != want {
			t.Errorf("%s: got %q %v", in, got, err)
		}
	}
	for _, bad := range []string{"http://evil.example", "javascript:alert(1)", "https://x.test/path", "https://u:p@x.test",
		"https://x.test/?a=1", "file:///etc/passwd", "https://x.test#frag"} {
		if _, err := originFromState(st(bad)); err == nil {
			t.Errorf("accepted %s", bad)
		}
	}
	for _, bad := range []string{"", "short.aGk", "abcdefghijklmnopqrstuvwxyz012345.", "abcdefghijklmnopqrstuvwxyz012345.!!!"} {
		if _, err := originFromState(bad); err == nil {
			t.Errorf("accepted state %q", bad)
		}
	}
}

func TestReturnURLUsesFragment(t *testing.T) {
	u := returnURL("https://printport.example.com", "code=c&state=s")
	if u != "https://printport.example.com/#/settings/ai/chatgpt-return?code=c&state=s" {
		t.Fatal(u)
	}
}
