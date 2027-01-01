package connectors

import (
	"context"
	"encoding/xml"
	"errors"
	"fmt"
	"io"
	"net/url"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"
)

var pageID = regexp.MustCompile(`^[0-9]{1,20}$`)

const maxDepth = 100

// Confluence reads the current pages of one Cloud space; a page with a read restriction, or below one, is left out.
type Confluence struct {
	API
	Space string
}

type page struct {
	ID         string `json:"id"`
	Status     string `json:"status"`
	Title      string `json:"title"`
	SpaceID    string `json:"spaceId"`
	ParentID   string `json:"parentId"`
	ParentType string `json:"parentType"`
	Version    struct {
		Number    int       `json:"number"`
		CreatedAt time.Time `json:"createdAt"`
	} `json:"version"`
	Body struct {
		Storage struct {
			Value string `json:"value"`
		} `json:"storage"`
	} `json:"body"`
}

func (p page) meta() (Meta, error) {
	if !pageID.MatchString(p.ID) || p.Version.Number <= 0 || p.Version.CreatedAt.IsZero() {
		return Meta{}, errors.New("confluence page without an id or version")
	}
	return Meta{Path: p.ID + ".md", Version: strconv.Itoa(p.Version.Number), ModifiedAt: p.Version.CreatedAt}, nil
}

// restricted asks for the read restrictions of a page; an unclear answer is an error.
func (c *Confluence) restricted(ctx context.Context, id string) (bool, error) {
	type list struct {
		Results *[]struct{} `json:"results"`
	}
	var reply struct {
		Restrictions struct {
			User  list `json:"user"`
			Group list `json:"group"`
		} `json:"restrictions"`
	}
	if err := c.required(ctx, "/wiki/rest/api/content/"+id+"/restriction/byOperation/read", nil, &reply); err != nil {
		return false, err
	}
	users, groups := reply.Restrictions.User.Results, reply.Restrictions.Group.Results
	if users == nil || groups == nil {
		return false, errors.New("confluence restrictions reply is not understood")
	}
	return len(*users) > 0 || len(*groups) > 0, nil
}

func (c *Confluence) pages(ctx context.Context) (map[string]page, error) {
	out := map[string]page{}
	query := url.Values{"limit": {"250"}}
	seen := map[string]bool{}
	for range maxPages {
		var reply struct {
			Results *[]page `json:"results"`
			Links   struct {
				Next string `json:"next"`
			} `json:"_links"`
		}
		if err := c.required(ctx, "/wiki/api/v2/spaces/"+c.Space+"/pages", query, &reply); err != nil {
			return nil, err
		}
		if reply.Results == nil {
			return nil, errors.New("confluence listing has no results field")
		}
		for _, p := range *reply.Results {
			if p.Status == "current" {
				out[p.ID] = p
			}
		}
		if reply.Links.Next == "" {
			return out, nil
		}
		next, err := url.Parse(reply.Links.Next)
		if err != nil || next.IsAbs() || next.Host != "" {
			return nil, errors.New("confluence next link is not a relative address")
		}
		cursor := next.Query().Get("cursor")
		if cursor == "" || seen[cursor] {
			return nil, errors.New("confluence next link has no new cursor")
		}
		seen[cursor] = true
		query.Set("cursor", cursor)
	}
	return nil, errors.New("confluence listing does not end")
}

// List checks the restrictions of every page, because a change of them does not change the page version.
func (c *Confluence) List(ctx context.Context) (Listing, error) {
	pages, err := c.pages(ctx)
	if err != nil {
		return Listing{}, fmt.Errorf("list confluence space: %w", err)
	}
	open := map[string]bool{}
	for id := range pages {
		if !pageID.MatchString(id) {
			return Listing{}, errors.New("confluence page id is not a number")
		}
		restricted, err := c.restricted(ctx, id)
		if err != nil {
			return Listing{}, fmt.Errorf("list confluence space: %w", err)
		}
		open[id] = !restricted
	}
	var out Listing
	for id, p := range pages {
		// A parent that is not a listed page, such as a folder, has unknown restrictions.
		visible := true
		for node, depth := id, 0; node != "" && visible; node, depth = pages[node].ParentID, depth+1 {
			current, known := pages[node]
			visible = known && open[node] && depth < maxDepth && (current.ParentID == "" || current.ParentType == "page")
		}
		if !visible {
			continue
		}
		meta, err := p.meta()
		if err != nil {
			return Listing{}, err
		}
		out.Documents = append(out.Documents, meta)
	}
	slices.SortFunc(out.Documents, func(a, b Meta) int { return strings.Compare(a.Path, b.Path) })
	return out, nil
}

// Read returns one page after checking it and every page above it again.
func (c *Confluence) Read(ctx context.Context, path string) (Document, error) {
	id, err := idOf(path, pageID)
	if err != nil {
		return Document{}, err
	}
	var found page
	if err := c.get(ctx, "/wiki/api/v2/pages/"+id, url.Values{"body-format": {"storage"}}, &found); err != nil {
		return Document{}, err
	}
	if found.ID != id || found.Status != "current" || found.SpaceID != c.Space {
		return Document{}, ErrNotFound
	}
	for node, depth := found, 0; ; depth++ {
		restricted, err := c.restricted(ctx, node.ID)
		if err != nil {
			return Document{}, err
		}
		if restricted || depth >= maxDepth {
			return Document{}, ErrNotFound
		}
		if node.ParentID == "" {
			break
		}
		if node.ParentType != "page" || !pageID.MatchString(node.ParentID) {
			return Document{}, ErrNotFound
		}
		var parent page
		if err := c.get(ctx, "/wiki/api/v2/pages/"+node.ParentID, nil, &parent); err != nil {
			return Document{}, err
		}
		if parent.ID != node.ParentID || parent.Status != "current" {
			return Document{}, ErrNotFound
		}
		node = parent
	}
	meta, err := found.meta()
	if err != nil {
		return Document{}, err
	}
	text, err := storageText(found.Body.Storage.Value)
	if err != nil {
		return Document{Meta: meta}, ErrRejected
	}
	return render(meta, found.Title, text)
}

var blocks = []string{"p", "li", "tr", "div", "br", "table", "ul", "ol", "plain-text-body", "rich-text-body", "h1", "h2", "h3", "h4", "h5", "h6"}

// storageText turns the XHTML storage format into Markdown headings and paragraphs.
func storageText(storage string) (string, error) {
	decoder := xml.NewDecoder(strings.NewReader("<root>" + storage + "</root>"))
	decoder.Strict, decoder.AutoClose, decoder.Entity = false, xml.HTMLAutoClose, xml.HTMLEntity
	var out strings.Builder
	for {
		token, err := decoder.Token()
		if errors.Is(err, io.EOF) {
			break
		}
		if err != nil {
			return "", fmt.Errorf("parse page body: %w", err)
		}
		switch t := token.(type) {
		case xml.StartElement:
			// Macro parameters are settings, not text.
			if t.Name.Local == "parameter" {
				if err := decoder.Skip(); err != nil {
					return "", fmt.Errorf("parse page body: %w", err)
				}
				continue
			}
			if slices.Contains(blocks, t.Name.Local) {
				out.WriteString("\n")
			}
			if name := t.Name.Local; len(name) == 2 && name[0] == 'h' && name[1] >= '1' && name[1] <= '6' {
				out.WriteString(strings.Repeat("#", int(name[1]-'0')) + " ")
			}
		case xml.EndElement:
			if slices.Contains(blocks, t.Name.Local) {
				out.WriteString("\n")
			}
		case xml.CharData:
			out.Write(t)
		}
	}
	var lines []string
	for _, line := range strings.Split(out.String(), "\n") {
		if line = strings.TrimSpace(line); line != "" {
			lines = append(lines, line)
		}
	}
	return strings.Join(lines, "\n\n"), nil
}
