package ui

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"testing"

	"github.com/mattn/go-runewidth"

	"github.com/dannyboy-1412/FPLBud/tui/internal/api"
	"github.com/dannyboy-1412/FPLBud/tui/internal/config"
	"github.com/dannyboy-1412/FPLBud/tui/internal/protocol"
)

func visibleWidth(line string) int {
	var b strings.Builder
	for i := 0; i < len(line); i++ {
		if line[i] != 0x1b {
			b.WriteByte(line[i])
			continue
		}
		if i+1 < len(line) && line[i+1] == '[' {
			i += 2
			for i < len(line) && (line[i] < 0x40 || line[i] > 0x7e) {
				i++
			}
		}
	}
	return runewidth.StringWidth(b.String())
}

func TestEmptyChatShowsSuggestions(t *testing.T) {
	m := newModel(config.Config{SiteURL: "https://fplbud.vercel.app", APIURL: "http://localhost:8000"}, true, "dark")
	m.width = 80
	m.height = 24
	m.mode = screenChat
	entry := 1
	m.me.Profile.EntryID = &entry
	got := m.render()
	if !strings.Contains(got, "Who should I captain?") || !strings.Contains(got, "enter send") {
		t.Fatalf("%s", got)
	}
	for _, line := range strings.Split(got, "\n") {
		if width := visibleWidth(line); width > 80 {
			t.Fatalf("line is %d wide: %q", width, line)
		}
	}
}

func TestDarkChatFitsTheTerminal(t *testing.T) {
	m := newModel(config.Config{SiteURL: "https://fplbud.vercel.app", APIURL: "http://localhost:8000"}, false, "dark")
	m.width = 80
	m.height = 24
	m.mode = screenChat
	entry := 1
	name := "Danny FC"
	m.me.Profile.EntryID = &entry
	m.me.Profile.TeamName = &name
	m.messages = []message{
		{kind: kindUser, text: "Who should I captain?"},
		{kind: kindAssistant, text: "Captain Haaland. He is at home.", messageID: 3},
	}
	for _, line := range strings.Split(m.render(), "\n") {
		if width := visibleWidth(line); width > 80 {
			t.Fatalf("line is %d wide: %q", width, line)
		}
	}
}

func TestOpenStartsANewChat(t *testing.T) {
	m := newModel(config.Config{APIURL: "https://fplbud.onrender.com", SiteURL: "https://fplbud.vercel.app"}, true, "dark")
	m.width = 80
	m.height = 24
	m.threadID = "old"
	m.messages = []message{{kind: kindUser, text: "yesterday"}}
	next, _ := m.gotDesk(deskMsg{
		enabled: true,
		threads: []api.Thread{{ID: "old"}},
	})
	if next.threadID != "" || len(next.messages) != 0 {
		t.Fatalf("thread %q messages %d", next.threadID, len(next.messages))
	}
	if !strings.Contains(next.render(), "Who should I captain?") {
		t.Fatal(next.render())
	}
}

func TestUnreachableAPIIsNotChatDisabled(t *testing.T) {
	m := newModel(config.Config{APIURL: "https://fplbud.onrender.com", SiteURL: "https://fplbud.vercel.app"}, true, "dark")
	m.mode = screenChat
	next, _ := m.gotDesk(deskMsg{reachErr: errors.New("dial")})
	if next.chatOff || next.capped() || !next.composerOpen() {
		t.Fatal("composer closed")
	}
	if !strings.Contains(next.banner(), "Can't reach the assistant") {
		t.Fatal(next.banner())
	}
}

func TestServerTextCannotMoveTheCursor(t *testing.T) {
	m := newModel(config.Config{SiteURL: "https://fplbud.vercel.app"}, true, "dark")
	m.width = 80
	m.height = 24
	m.mode = screenChat
	entry := 1
	m.me.Profile.EntryID = &entry
	m.messages = []message{{kind: kindUser, text: "hello\x1b[2J\x1b]52;c;eA==\x07"}}
	got := m.render()
	if strings.Contains(got, "[2J") || strings.Contains(got, "52;") {
		t.Fatalf("%q", got)
	}
	if !strings.Contains(got, "hello") {
		t.Fatal(got)
	}
}

func askingModel() model {
	m := menuModel(true)
	m.streaming = true
	m.lastSent = "Who should I captain?"
	m.messages = []message{{kind: kindUser, text: m.lastSent}, {kind: kindAssistant, pending: true}}
	return m
}

func TestQueuedQuestionShowsItsPlace(t *testing.T) {
	m := askingModel()
	place := 3
	m, _ = m.gotStream(api.StreamMsg{Event: protocol.Status{Phase: "queued", Position: &place}})
	if got := m.render(); !strings.Contains(got, "Chat is busy. You're 3rd in line.") || strings.Contains(got, "Thinking") {
		t.Fatal(got)
	}
	m, _ = m.gotStream(api.StreamMsg{Event: protocol.Status{Phase: "thinking"}})
	if got := m.render(); strings.Contains(got, "in line") || !strings.Contains(got, "Thinking") {
		t.Fatal(got)
	}
}

func TestExpiredWaitPutsTheQuestionBack(t *testing.T) {
	m := askingModel()
	m, _ = m.gotStream(api.StreamMsg{Event: protocol.ErrorEvent{Code: "BUSY", Message: "Chat is still busy.", Retryable: true}})
	m, _ = m.gotStream(api.StreamMsg{Event: protocol.Done{Status: "error"}})
	m, _ = m.gotStream(api.StreamMsg{Done: true})
	if m.streaming || m.input.Value() != "Who should I captain?" || !strings.Contains(m.render(), "Chat is still busy.") {
		t.Fatal(m.render())
	}
}

func TestRefusedQuestionShowsTheReasonAndComesBack(t *testing.T) {
	m := askingModel()
	before, left := 9, 4
	m.usage = &api.Usage{TurnsLeft: &before}
	m, _ = m.failSend(streamFailed{id: "thread", err: &api.Error{
		Status: 409, Code: "USER_BUSY", Message: "Another chat is still answering.", TurnsLeft: &left,
	}})
	if m.input.Value() != "Who should I captain?" || len(m.messages) != 0 || *m.usage.TurnsLeft != 4 {
		t.Fatalf("%q %d %d", m.input.Value(), len(m.messages), *m.usage.TurnsLeft)
	}
	if !strings.Contains(m.render(), "Another chat is still answering.") {
		t.Fatal(m.render())
	}
	m, _ = m.send("Again")
	if m.notice != "" {
		t.Fatal(m.notice)
	}
	m.stopStream(false)
}

func TestStoppedSendDoesNotDisturbTheNextOne(t *testing.T) {
	m := askingModel()
	next, _ := m.failSend(streamFailed{err: fmt.Errorf("post: %w", context.Canceled)})
	if !next.streaming || next.notice != "" || len(next.messages) != 2 {
		t.Fatalf("%#v", next.messages)
	}
}
