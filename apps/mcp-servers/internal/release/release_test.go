package release

import (
	"encoding/json"
	"os"
	"testing"
)

// The same vectors are checked against the gateway route in tests/release/canary_test.py.
func TestPickFollowsTheSharedVectors(t *testing.T) {
	data, err := os.ReadFile("testdata/vectors.json")
	if err != nil {
		t.Fatal(err)
	}
	var vectors []struct {
		ID      string `json:"id"`
		Share10 bool   `json:"share10"`
	}
	if err := json.Unmarshal(data, &vectors); err != nil {
		t.Fatal(err)
	}
	for _, v := range vectors {
		want := "old"
		if v.Share10 {
			want = "new"
		}
		if got := Pick(v.ID, 10, "old", "new"); got != want {
			t.Errorf("Pick(%q, 10) = %q, want %q", v.ID, got, want)
		}
	}
}

func TestShareBounds(t *testing.T) {
	const id = "6f1c2a8e-0b7d-4f43-9a51-2d9c4e7b1a00"
	if got := Pick(id, 0, "old", "new"); got != "old" {
		t.Errorf("share 0 = %q", got)
	}
	if got := Pick("", 100, "old", "new"); got != "new" {
		t.Errorf("share 100 = %q", got)
	}
	if got := Pick(id, 50, "old", "new"); got != "old" {
		t.Errorf("unsupported share = %q", got)
	}
}
