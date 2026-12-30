package gaps

import (
	"context"
	"errors"
	"reflect"
	"strings"
	"testing"
	"time"
)

func at(text string) time.Time {
	t, err := time.Parse(time.RFC3339, text)
	if err != nil {
		panic(err)
	}
	return t
}

func TestWeek(t *testing.T) {
	for now, want := range map[string]string{
		"2026-12-28T00:00:00Z":      "2026-12-21T00:00:00Z", // Monday
		"2026-12-30T12:00:00Z":      "2026-12-21T00:00:00Z",
		"2027-01-03T23:59:59Z":      "2026-12-21T00:00:00Z", // Sunday
		"2027-01-04T01:00:00+02:00": "2026-12-21T00:00:00Z", // still Sunday in UTC
	} {
		from, to := Week(at(now))
		if !from.Equal(at(want)) || !to.Equal(at(want).AddDate(0, 0, 7)) {
			t.Errorf("%s: %v to %v", now, from, to)
		}
	}
}

func TestDigests(t *testing.T) {
	from, to := at("2026-12-21T00:00:00Z"), at("2026-12-28T00:00:00Z")
	ask := func(group, text string, offset time.Duration) Question {
		return Question{Group: group, Text: text, AskedAt: from.Add(offset)}
	}
	sections := []Section{
		{Owner: "support-lead", Groups: []string{"support"}},
		{Owner: "sales-lead", Groups: []string{"sales", "support"}},
		{Owner: "support-lead", Groups: []string{"support"}},
		{Owner: "", Groups: []string{"hr"}},
	}
	got := Digests([]Question{
		ask("sales", "Яка ставка ПДВ?", 0),
		ask("support", "Чи є мобільний застосунок?", time.Hour),
		ask("support", "  чи є МОБІЛЬНИЙ застосунок ", 2*time.Hour),
		ask("support", "Коли реліз?", 3*time.Hour),
		ask("support", "раніше періоду", -time.Second),
		ask("support", "пізніше періоду", 7*24*time.Hour),
		ask("hr", "Скільки днів відпустки?", 0),
		ask("support", "   ", 0),
	}, sections, from, to)
	support := []Item{{"Чи є мобільний застосунок?", 2}, {"Коли реліз?", 1}}
	want := []Digest{
		// Only groups that read a section reach its owner.
		{Owner: "", Items: []Item{{"Скільки днів відпустки?", 1}}},
		{Owner: "sales-lead", Items: []Item{support[0], {"Коли реліз?", 1}, {"Яка ставка ПДВ?", 1}}},
		{Owner: "support-lead", Items: support},
	}
	if !reflect.DeepEqual(got, want) {
		t.Errorf("got %+v\nwant %+v", got, want)
	}
}

func TestLongQuestionIsCut(t *testing.T) {
	from := at("2026-12-21T00:00:00Z")
	got := Digests([]Question{{Group: "support", Text: strings.Repeat("я", 500), AskedAt: from}}, nil, from, from.AddDate(0, 0, 7))
	if len(got) != 1 || len([]rune(got[0].Items[0].Text)) != maxRunes {
		t.Fatalf("%+v", got)
	}
}

type sender struct {
	sent []string
	fail string
}

func (s *sender) Send(_ context.Context, d Digest) error {
	if d.Owner == s.fail {
		return errors.New("refused")
	}
	s.sent = append(s.sent, d.Owner)
	return nil
}

func TestSend(t *testing.T) {
	s := &sender{fail: "a"}
	err := Send(context.Background(), s, []Digest{{Owner: ""}, {Owner: "a"}, {Owner: "b"}})
	// One failure does not stop the others, and questions without an owner are reported, not dropped.
	if err == nil || !reflect.DeepEqual(s.sent, []string{"b"}) || !strings.Contains(err.Error(), "owner") {
		t.Fatalf("%v, sent %v", err, s.sent)
	}
}
