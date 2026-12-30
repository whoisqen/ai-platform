package main

import "testing"

func TestSummaryConfig(t *testing.T) {
	for name, c := range map[string]struct {
		env           map[string]string
		enabled, fail bool
	}{
		"unset":         {map[string]string{}, false, false},
		"prune only":    {map[string]string{"QDRANT_SUMMARIES_COLLECTION": "summaries"}, true, false},
		"write":         {map[string]string{"QDRANT_SUMMARIES_COLLECTION": "summaries", "SUMMARY_URL": "http://127.0.0.1", "SUMMARY_MODEL": "chat"}, true, false},
		"no collection": {map[string]string{"SUMMARY_URL": "http://127.0.0.1", "SUMMARY_MODEL": "chat"}, false, true},
		"documents":     {map[string]string{"QDRANT_SUMMARIES_COLLECTION": "documents"}, false, true},
		"no model":      {map[string]string{"QDRANT_SUMMARIES_COLLECTION": "summaries", "SUMMARY_URL": "http://127.0.0.1"}, false, true},
	} {
		got, err := loadSummaryConfig(func(key string) string { return c.env[key] }, "documents")
		if (got != nil) != c.enabled || (err != nil) != c.fail {
			t.Errorf("%s: %v %v", name, got, err)
		}
	}
}
