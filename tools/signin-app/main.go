// Printport Sign-in: returns the browser to Printport after "Continue with ChatGPT".
//
// OpenAI sends the browser to http://127.0.0.1:1457/auth/callback after you approve access.
// This app listens there (loopback only) and sends the browser on to the Printport that
// started the sign-in. That Printport address is carried in the OAuth "state". The callback
// parameters travel in the URL fragment, which browsers never send to servers or proxies.
//
// The app holds no secrets and makes no network requests. The authorization code is useless
// without the PKCE verifier that only the Printport server has. A Printport address is used
// only after you confirm it once on a local page; it is then remembered.
package main

import (
	"crypto/rand"
	"crypto/subtle"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"html/template"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"time"
)

const (
	listenAddr = "127.0.0.1:1457"
	idleLimit  = 15 * time.Minute
)

var version = "dev"

type trustStore struct {
	path    string
	Origins []string `json:"origins"`
}

func loadTrust() *trustStore {
	t := &trustStore{}
	if dir, err := os.UserConfigDir(); err == nil {
		t.path = filepath.Join(dir, "Printport", "signin-trusted.json")
		if b, err := os.ReadFile(t.path); err == nil {
			_ = json.Unmarshal(b, t)
		}
	}
	return t
}

func (t *trustStore) has(origin string) bool {
	for _, o := range t.Origins {
		if o == origin {
			return true
		}
	}
	return false
}

func (t *trustStore) add(origin string) {
	if t.has(origin) || t.path == "" {
		return
	}
	t.Origins = append(t.Origins, origin)
	_ = os.MkdirAll(filepath.Dir(t.path), 0o700)
	if b, err := json.Marshal(t); err == nil {
		_ = os.WriteFile(t.path, b, 0o600)
	}
}

// originFromState extracts and validates the Printport origin carried in the OAuth state.
func originFromState(state string) (string, error) {
	i := strings.LastIndexByte(state, '.')
	if i < 16 || i == len(state)-1 {
		return "", errors.New("this sign-in did not come from Printport")
	}
	raw, err := base64.RawURLEncoding.DecodeString(state[i+1:])
	if err != nil {
		return "", errors.New("this sign-in did not come from Printport")
	}
	u, err := url.Parse(string(raw))
	if err != nil || u.Host == "" || u.User != nil || (u.Path != "" && u.Path != "/") || u.RawQuery != "" || u.Fragment != "" {
		return "", errors.New("the Printport address in this sign-in is not valid")
	}
	host := u.Hostname()
	local := host == "localhost" || net.ParseIP(host) != nil && net.ParseIP(host).IsLoopback()
	if u.Scheme != "https" && !(u.Scheme == "http" && (local || net.ParseIP(host) != nil && net.ParseIP(host).IsPrivate())) {
		return "", errors.New("Printport must use https")
	}
	return u.Scheme + "://" + u.Host, nil
}

func returnURL(origin, rawQuery string) string {
	return origin + "/#/settings/ai/chatgpt-return?" + rawQuery
}

var page = template.Must(template.New("p").Parse(`<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Printport Sign-in</title>
<meta name="referrer" content="no-referrer">
<style>body{font:16px/1.5 system-ui,sans-serif;background:#0b1320;color:#e8edf5;display:grid;place-items:center;min-height:100vh;margin:0}
main{max-width:520px;padding:32px;background:#13203a;border-radius:16px;border:1px solid #24365a}
h1{font-size:1.4rem;margin:0 0 12px}.host{font-family:ui-monospace,monospace;background:#0b1320;padding:4px 8px;border-radius:6px}
button,a.btn{display:inline-block;margin-top:16px;padding:12px 20px;border-radius:10px;border:0;background:#22c55e;color:#04140a;font-weight:700;font-size:1rem;cursor:pointer;text-decoration:none}
.muted{color:#9fb0c8;font-size:.9rem}</style></head><body><main>{{.}}</main></body></html>`))

func render(w http.ResponseWriter, status int, body template.HTML) {
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("Referrer-Policy", "no-referrer")
	w.Header().Set("X-Frame-Options", "DENY")
	w.WriteHeader(status)
	_ = page.Execute(w, body)
}

func main() {
	trust := loadTrust()
	var once sync.Once
	done := make(chan struct{})
	finish := func() { once.Do(func() { close(done) }) }
	activity := make(chan struct{}, 1)

	// A new Printport address is trusted only through the confirmation page this app rendered: its link
	// carries a one-time value only this app knows, so a crafted link cannot skip the question.
	var pendingMu sync.Mutex
	pending := map[string]string{}

	mux := http.NewServeMux()
	mux.HandleFunc("/auth/callback", func(w http.ResponseWriter, r *http.Request) {
		select {
		case activity <- struct{}{}:
		default:
		}
		origin, err := originFromState(r.URL.Query().Get("state"))
		if err != nil {
			render(w, http.StatusBadRequest, template.HTML("<h1>Sign-in not forwarded</h1><p>"+template.HTMLEscapeString(err.Error())+
				".</p><p class=muted>Start again from Printport → Settings → AI providers → Continue with ChatGPT.</p>"))
			return
		}
		target := returnURL(origin, r.URL.RawQuery)
		state := r.URL.Query().Get("state")
		confirm := r.URL.Query().Get("confirm")
		if confirm != "" {
			pendingMu.Lock()
			want, ok := pending[state]
			delete(pending, state)
			pendingMu.Unlock()
			if !ok || subtle.ConstantTimeCompare([]byte(confirm), []byte(want)) != 1 {
				render(w, http.StatusBadRequest, template.HTML("<h1>Sign-in not forwarded</h1><p>This confirmation link was not issued by this app.</p>"+
					"<p class=muted>Start again from Printport → Settings → AI providers → Continue with ChatGPT.</p>"))
				return
			}
		}
		if confirm == "" && !trust.has(origin) {
			// First time for this Printport: ask once, so no other site can use this app as a relay.
			nonce := make([]byte, 16)
			if _, err := rand.Read(nonce); err != nil {
				render(w, http.StatusInternalServerError, template.HTML("<h1>Sign-in not forwarded</h1><p>No secure random source.</p>"))
				return
			}
			pendingMu.Lock()
			pending[state] = hex.EncodeToString(nonce)
			pendingMu.Unlock()
			q := r.URL.Query()
			q.Set("confirm", hex.EncodeToString(nonce))
			render(w, http.StatusOK, template.HTML(fmt.Sprintf(`<h1>Return to Printport?</h1>
<p>ChatGPT approved the sign-in. Send it to your Printport at <span class=host>%s</span>?</p>
<p class=muted>Only continue if this is your Printport address. You will not be asked again for it.</p>
<a class=btn href="/auth/callback?%s">Yes, continue to Printport</a>`, template.HTMLEscapeString(origin), template.HTMLEscapeString(q.Encode()))))
			return
		}
		if confirm != "" {
			trust.add(origin)
			q := r.URL.Query()
			q.Del("confirm")
			target = returnURL(origin, q.Encode())
		}
		w.Header().Set("Cache-Control", "no-store")
		w.Header().Set("Referrer-Policy", "no-referrer")
		http.Redirect(w, r, target, http.StatusFound)
		fmt.Println("Sent the sign-in back to Printport. You can close this window.")
		go func() { time.Sleep(3 * time.Second); finish() }()
	})
	mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/" {
			http.NotFound(w, r)
			return
		}
		render(w, http.StatusOK, template.HTML(`<h1>Printport Sign-in is ready</h1>
<p>Go back to Printport and click <b>Continue with ChatGPT</b>. After you approve access, you return to Printport automatically.</p>
<p class=muted>This window closes by itself afterwards, or after 15 minutes.</p>`))
	})

	ln, err := net.Listen("tcp", listenAddr)
	if err != nil {
		fmt.Println("Printport Sign-in is already running, or another program uses port 1457.")
		fmt.Println("If the sign-in page does not return to Printport, close other copies and try again.")
		pause()
		os.Exit(1)
	}
	srv := &http.Server{Handler: mux, ReadHeaderTimeout: 10 * time.Second}
	go func() { _ = srv.Serve(ln) }()

	fmt.Printf("Printport Sign-in %s is ready.\n\n", version)
	fmt.Println("Go back to Printport and click \"Continue with ChatGPT\".")
	fmt.Println("After you approve access you return to Printport automatically.")
	fmt.Println("This window closes by itself afterwards (or after 15 minutes).")
	if len(os.Args) < 2 || os.Args[1] != "--no-browser" {
		openBrowser("http://" + listenAddr + "/")
	}

	timer := time.NewTimer(idleLimit)
	for {
		select {
		case <-done:
			_ = srv.Close()
			return
		case <-activity:
			timer.Reset(idleLimit)
		case <-timer.C:
			fmt.Println("No sign-in arrived within 15 minutes; closing.")
			_ = srv.Close()
			return
		}
	}
}

func openBrowser(u string) {
	var cmd *exec.Cmd
	switch runtime.GOOS {
	case "windows":
		cmd = exec.Command("rundll32", "url.dll,FileProtocolHandler", u)
	case "darwin":
		cmd = exec.Command("open", u)
	default:
		cmd = exec.Command("xdg-open", u)
	}
	_ = cmd.Start()
}

func pause() {
	if runtime.GOOS == "windows" {
		fmt.Println("\nPress Enter to close.")
		var b [1]byte
		_, _ = os.Stdin.Read(b[:])
	}
}
