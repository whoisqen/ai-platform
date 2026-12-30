package lexical

import (
	"encoding/json"
	"os"
	"slices"
	"testing"
)

func TestTermsGolden(t *testing.T) {
	data, err := os.ReadFile("testdata/terms.json")
	if err != nil {
		t.Fatal(err)
	}
	var cases []struct {
		Text  string   `json:"text"`
		Terms []string `json:"terms"`
	}
	if err := json.Unmarshal(data, &cases); err != nil {
		t.Fatal(err)
	}
	for _, c := range cases {
		if got := Terms(c.Text); !slices.Equal(got, c.Terms) {
			t.Errorf("Terms(%q) = %q, want %q", c.Text, got, c.Terms)
		}
	}
}

func TestVector(t *testing.T) {
	v := Vector("exp exp other")
	if len(v.Indices) != 2 || len(v.Values) != 2 || !slices.IsSorted(v.Indices) {
		t.Fatalf("%+v", v)
	}
	// A repeated term weighs more, but less than twice.
	low, high := min(v.Values[0], v.Values[1]), max(v.Values[0], v.Values[1])
	if high <= low || high >= 2*low {
		t.Fatalf("%+v", v)
	}
	if e := Vector("  "); e.Indices == nil || e.Values == nil || len(e.Indices) != 0 {
		t.Fatalf("empty vector must encode as empty arrays: %+v", e)
	}
}
