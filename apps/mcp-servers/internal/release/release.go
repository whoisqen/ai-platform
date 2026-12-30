// Package release picks the release that serves a conversation, by the same rule as apps/gateway/chart/templates/canary.yaml.
package release

import "strconv"

// The last byte of a random conversation UUID is the hash bucket; 26 of 256 buckets are about 10%.
const canaryBuckets = 26

// Pick returns candidate for the conversations inside the share; only the shares 10 and 100 move traffic.
func Pick(conversationID string, share int, stable, candidate string) string {
	switch share {
	case 100:
		return candidate
	case 10:
		if len(conversationID) >= 2 {
			bucket, err := strconv.ParseUint(conversationID[len(conversationID)-2:], 16, 8)
			if err == nil && bucket < canaryBuckets {
				return candidate
			}
		}
	}
	return stable
}
