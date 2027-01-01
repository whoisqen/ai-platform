package connectors

import (
	"context"
	"errors"
	"fmt"
	"maps"
	"net/url"
	"slices"
	"strings"
	"time"
)

// Records reads a CRM or helpdesk through the imitation contract in README.md; restricted records are left out.
type Records struct{ API }

type record struct {
	ID         string            `json:"id"`
	UpdatedAt  string            `json:"updated_at"`
	Title      string            `json:"title"`
	Body       string            `json:"body"`
	Fields     map[string]string `json:"fields"`
	Restricted bool              `json:"restricted"`
}

func (r record) meta() (Meta, error) {
	updated, err := time.Parse(time.RFC3339, r.UpdatedAt)
	if err != nil || !documentID.MatchString(r.ID) {
		return Meta{}, errors.New("record without a valid id and update time")
	}
	return Meta{Path: r.ID + ".md", Version: r.UpdatedAt, ModifiedAt: updated}, nil
}

// List follows the cursor until it is empty; a reply without the field is an error.
func (r *Records) List(ctx context.Context) (Listing, error) {
	query := url.Values{}
	var out Listing
	seen := map[string]bool{}
	for range maxPages {
		var reply struct {
			Records *[]record `json:"records"`
			Next    *string   `json:"next_cursor"`
		}
		if err := r.required(ctx, "/api/records", query, &reply); err != nil {
			return Listing{}, fmt.Errorf("list records: %w", err)
		}
		if reply.Records == nil || reply.Next == nil {
			return Listing{}, errors.New("record listing is incomplete")
		}
		for _, found := range *reply.Records {
			if found.Restricted {
				continue
			}
			meta, err := found.meta()
			if err != nil {
				return Listing{}, err
			}
			out.Documents = append(out.Documents, meta)
		}
		if *reply.Next == "" {
			return out, nil
		}
		if seen[*reply.Next] {
			return Listing{}, errors.New("record listing repeats a page")
		}
		seen[*reply.Next] = true
		query.Set("cursor", *reply.Next)
	}
	return Listing{}, errors.New("record listing does not end")
}

// Read returns one record.
func (r *Records) Read(ctx context.Context, path string) (Document, error) {
	id, err := idOf(path, documentID)
	if err != nil {
		return Document{}, err
	}
	var found record
	if err := r.get(ctx, "/api/records/"+id, nil, &found); err != nil {
		return Document{}, err
	}
	if found.ID != id || found.Restricted {
		return Document{}, ErrNotFound
	}
	meta, err := found.meta()
	if err != nil {
		return Document{}, err
	}
	var fields []string
	for _, name := range slices.Sorted(maps.Keys(found.Fields)) {
		fields = append(fields, name+": "+found.Fields[name])
	}
	return render(meta, found.Title, strings.Join(fields, "\n"), found.Body)
}
