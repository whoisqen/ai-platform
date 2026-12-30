package audit

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"io"
	"regexp"
	"time"

	"github.com/klauspost/compress/zstd"
	"github.com/minio/minio-go/v7"
)

const (
	// Records stay searchable for this many full days.
	searchableDays = 30
	// Partitions are created this far ahead, so a few missed runs do not stop the log.
	ahead = 14
	// One day of job delay and 7 days of noncurrent versions still end within 12 months (004 FR-011).
	expireDays = 355
	prefix     = "audit/"
)

var archiveKey = regexp.MustCompile(`^audit/(\d{4}/\d{2}/\d{2})/[0-9a-f]+\.jsonl\.zst$`)

// Log is the searchable part of the action log.
type Log interface {
	EnsurePartitions(ctx context.Context, from, to time.Time) error
	Days(ctx context.Context) ([]time.Time, error)
	Records(ctx context.Context, day time.Time) ([]Record, error)
	Drop(ctx context.Context, day time.Time, count int) error
}

// Objects is the archive storage.
type Objects interface {
	Put(ctx context.Context, key string, data []byte) error
	Get(ctx context.Context, key string) ([]byte, error)
	List(ctx context.Context) ([]string, error)
	Delete(ctx context.Context, key string) error
}

func dayOf(t time.Time) time.Time {
	y, m, d := t.UTC().Date()
	return time.Date(y, m, d, 0, 0, 0, 0, time.UTC)
}

// The hash keeps a second upload of a day from overwriting the first.
func objectKey(day time.Time, data []byte) string {
	sum := sha256.Sum256(data)
	return fmt.Sprintf("%s%s/%x.jsonl.zst", prefix, day.Format("2006/01/02"), sum[:8])
}

// Archive moves days older than 30 days to storage and deletes objects near 12 months.
func Archive(ctx context.Context, log Log, objects Objects, now time.Time) error {
	today := dayOf(now)
	if err := log.EnsurePartitions(ctx, today, today.AddDate(0, 0, ahead)); err != nil {
		return err
	}
	// Expiry runs first, so a failing upload cannot postpone deletion.
	keys, err := objects.List(ctx)
	if err != nil {
		return fmt.Errorf("list archive: %w", err)
	}
	for _, key := range keys {
		match := archiveKey.FindStringSubmatch(key)
		if match == nil {
			continue
		}
		day, err := time.Parse("2006/01/02", match[1])
		if err == nil && !day.After(today.AddDate(0, 0, -expireDays)) {
			if err := objects.Delete(ctx, key); err != nil {
				return fmt.Errorf("delete %s: %w", key, err)
			}
		}
	}
	days, err := log.Days(ctx)
	if err != nil {
		return err
	}
	for _, day := range days {
		if !day.Before(today.AddDate(0, 0, -searchableDays)) {
			continue
		}
		if err := archiveDay(ctx, log, objects, day); err != nil {
			return fmt.Errorf("day %s: %w", day.Format(time.DateOnly), err)
		}
	}
	return nil
}

func archiveDay(ctx context.Context, log Log, objects Objects, day time.Time) error {
	records, err := log.Records(ctx, day)
	if err != nil {
		return err
	}
	if len(records) > 0 {
		var plain bytes.Buffer
		encoder := json.NewEncoder(&plain)
		for _, record := range records {
			if err := encoder.Encode(record); err != nil {
				return fmt.Errorf("encode: %w", err)
			}
		}
		writer, err := zstd.NewWriter(nil)
		if err != nil {
			return fmt.Errorf("zstd: %w", err)
		}
		packed := writer.EncodeAll(plain.Bytes(), nil)
		key := objectKey(day, packed)
		if err := objects.Put(ctx, key, packed); err != nil {
			return fmt.Errorf("upload: %w", err)
		}
		// Records leave the database only after the upload is read back.
		stored, err := objects.Get(ctx, key)
		if err != nil {
			return fmt.Errorf("verify: %w", err)
		}
		if !bytes.Equal(stored, packed) {
			return fmt.Errorf("verify: %s differs from the upload", key)
		}
	}
	return log.Drop(ctx, day, len(records))
}

// S3 is the archive in an S3 bucket.
type S3 struct {
	Client *minio.Client
	Bucket string
}

// Put uploads one object.
func (s S3) Put(ctx context.Context, key string, data []byte) error {
	_, err := s.Client.PutObject(ctx, s.Bucket, key, bytes.NewReader(data), int64(len(data)), minio.PutObjectOptions{ContentType: "application/zstd"})
	return err
}

// Get downloads one object.
func (s S3) Get(ctx context.Context, key string) ([]byte, error) {
	object, err := s.Client.GetObject(ctx, s.Bucket, key, minio.GetObjectOptions{})
	if err != nil {
		return nil, err
	}
	defer object.Close()
	return io.ReadAll(object)
}

// List returns the keys of the archive.
func (s S3) List(ctx context.Context) ([]string, error) {
	var keys []string
	for object := range s.Client.ListObjects(ctx, s.Bucket, minio.ListObjectsOptions{Prefix: prefix, Recursive: true}) {
		if object.Err != nil {
			return nil, object.Err
		}
		keys = append(keys, object.Key)
	}
	return keys, nil
}

// Delete removes one object.
func (s S3) Delete(ctx context.Context, key string) error {
	return s.Client.RemoveObject(ctx, s.Bucket, key, minio.RemoveObjectOptions{})
}
