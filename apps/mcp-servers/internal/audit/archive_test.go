package audit

import (
	"context"
	"errors"
	"strings"
	"testing"
	"time"

	"github.com/klauspost/compress/zstd"
)

type fakeLog struct {
	days    map[time.Time][]Record
	ensured [2]time.Time
}

func (f *fakeLog) EnsurePartitions(_ context.Context, from, to time.Time) error {
	f.ensured = [2]time.Time{from, to}
	return nil
}

func (f *fakeLog) Days(context.Context) ([]time.Time, error) {
	var days []time.Time
	for day := range f.days {
		days = append(days, day)
	}
	return days, nil
}

func (f *fakeLog) Records(_ context.Context, day time.Time) ([]Record, error) {
	return f.days[day], nil
}

func (f *fakeLog) Drop(_ context.Context, day time.Time, count int) error {
	if count != len(f.days[day]) {
		return errors.New("count changed")
	}
	delete(f.days, day)
	return nil
}

type fakeObjects struct {
	data    map[string][]byte
	corrupt bool
}

func (f *fakeObjects) Put(_ context.Context, key string, data []byte) error {
	f.data[key] = data
	return nil
}

func (f *fakeObjects) Get(_ context.Context, key string) ([]byte, error) {
	if f.corrupt {
		return []byte("broken"), nil
	}
	return f.data[key], nil
}

func (f *fakeObjects) List(context.Context) ([]string, error) {
	var keys []string
	for key := range f.data {
		keys = append(keys, key)
	}
	return keys, nil
}

func (f *fakeObjects) Delete(_ context.Context, key string) error {
	delete(f.data, key)
	return nil
}

var now = time.Date(2027, 3, 1, 12, 0, 0, 0, time.UTC)

func ago(days int) time.Time { return dayOf(now).AddDate(0, 0, -days) }

func TestArchiveMovesOnlyOldDays(t *testing.T) {
	log := &fakeLog{days: map[time.Time][]Record{ago(31): {valid()}, ago(30): {valid()}}}
	objects := &fakeObjects{data: map[string][]byte{}}
	if err := Archive(context.Background(), log, objects, now); err != nil {
		t.Fatal(err)
	}
	if len(log.days) != 1 || log.days[ago(30)] == nil || len(objects.data) != 1 {
		t.Fatalf("days %v, objects %d", log.days, len(objects.data))
	}
	for key, data := range objects.data {
		reader, _ := zstd.NewReader(nil)
		plain, err := reader.DecodeAll(data, nil)
		if err != nil || !strings.Contains(string(plain), `"call_id":"c1"`) || !strings.HasSuffix(key, ".jsonl.zst") {
			t.Fatalf("%s: %q %v", key, plain, err)
		}
	}
	if log.ensured[1].Before(dayOf(now).AddDate(0, 0, 14)) {
		t.Fatalf("partitions only until %v", log.ensured[1])
	}
}

func TestFailedVerificationKeepsRecords(t *testing.T) {
	log := &fakeLog{days: map[time.Time][]Record{ago(40): {valid()}}}
	if Archive(context.Background(), log, &fakeObjects{data: map[string][]byte{}, corrupt: true}, now) == nil {
		t.Fatal("no error")
	}
	if len(log.days) != 1 {
		t.Fatal("records dropped")
	}
}

func TestExpiryStaysWithinTwelveMonths(t *testing.T) {
	objects := &fakeObjects{data: map[string][]byte{
		objectKey(ago(expireDays), []byte("a")):   nil,
		objectKey(ago(expireDays-1), []byte("b")): nil,
		"backup/other": nil,
	}}
	if err := Archive(context.Background(), &fakeLog{}, objects, now); err != nil {
		t.Fatal(err)
	}
	if len(objects.data) != 2 {
		t.Fatalf("objects: %v", objects.data)
	}
	// One day of job delay and 7 days of noncurrent versions still end within 12 months.
	if expireDays+1+7 > 365 {
		t.Fatal("expiry too late")
	}
}
