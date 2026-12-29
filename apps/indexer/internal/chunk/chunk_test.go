package chunk

import (
	"slices"
	"strings"
	"testing"
	"unicode/utf8"
)

func inputs(chunks []Chunk) []string {
	out := []string{}
	for _, c := range chunks {
		out = append(out, c.Input())
	}
	return out
}

func TestSplitMarkdownByHeadingsAndParagraphs(t *testing.T) {
	doc := "# Guide\r\n\r\nIntro.\r\n\r\n## Reset\r\nStep one.\r\n\r\nStep two.\r\n\r\n## Export\r\n\r\nStep three.\r\n"
	want := []string{"Guide\n\nIntro.", "Guide > Reset\n\nStep one.", "Guide > Reset\n\nStep two.", "Guide > Export\n\nStep three."}
	if got := inputs(Split(doc, true, 1000)); !slices.Equal(got, want) {
		t.Fatalf("got %q", got)
	}
}

func TestSplitKeepsCodeFences(t *testing.T) {
	doc := "# T\n\n```sh\n# not a heading\n\necho 1\n```\n"
	want := []string{"T\n\n```sh\n# not a heading\n\necho 1\n```"}
	if got := inputs(Split(doc, true, 1000)); !slices.Equal(got, want) {
		t.Fatalf("got %q", got)
	}
}

func TestSplitPlainTextIgnoresHashes(t *testing.T) {
	want := []string{"# one", "two"}
	if got := inputs(Split("# one\n\ntwo\n", false, 1000)); !slices.Equal(got, want) {
		t.Fatalf("got %q", got)
	}
}

func TestSplitLongParagraph(t *testing.T) {
	doc := strings.Repeat("слово ", 100)
	chunks := Split(doc, false, 50)
	if len(chunks) < 12 {
		t.Fatalf("got %d chunks", len(chunks))
	}
	words := 0
	for _, c := range chunks {
		if n := utf8.RuneCountInString(c.Body); n > 50 {
			t.Fatalf("chunk of %d runes", n)
		}
		words += len(strings.Fields(c.Body))
	}
	if words != 100 {
		t.Fatalf("got %d words", words)
	}
	if got := Split(strings.Repeat("x", 120), false, 50); len(got) != 3 {
		t.Fatalf("unbroken text: %d chunks", len(got))
	}
}

func TestSplitKeepsHashInTitle(t *testing.T) {
	if got := inputs(Split("## C# ##\n\nText.\n", true, 100)); !slices.Equal(got, []string{"C#\n\nText."}) {
		t.Fatalf("got %q", got)
	}
}

func TestSplitEmpty(t *testing.T) {
	if got := Split(" \n\n", true, 100); len(got) != 0 {
		t.Fatalf("got %v", got)
	}
}

func TestSplitHeadingOnlyKeepsTitle(t *testing.T) {
	if got := inputs(Split("# Only a title\n", true, 100)); !slices.Equal(got, []string{"Only a title"}) {
		t.Fatalf("got %q", got)
	}
}
