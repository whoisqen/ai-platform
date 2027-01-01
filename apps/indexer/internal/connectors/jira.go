package connectors

import (
	"context"
	"errors"
	"fmt"
	"net/url"
	"regexp"
	"strings"
	"time"
)

var issueKey = regexp.MustCompile(`^[A-Z][A-Z0-9_]{0,49}-[0-9]{1,12}$`)

const jiraTime = "2006-01-02T15:04:05.000-0700"

// Jira reads the issues of one Cloud project; issues with a security level and restricted comments are left out.
type Jira struct {
	API
	Project string
}

// node is a part of the Atlassian document format.
type node struct {
	Type    string `json:"type"`
	Text    string `json:"text"`
	Content []node `json:"content"`
}

func (n node) write(out *strings.Builder) {
	out.WriteString(n.Text)
	if n.Type == "hardBreak" {
		out.WriteString("\n")
	}
	for _, child := range n.Content {
		child.write(out)
	}
	if n.Type == "paragraph" || n.Type == "heading" || n.Type == "codeBlock" {
		out.WriteString("\n\n")
	}
}

func (n node) String() string {
	var out strings.Builder
	n.write(&out)
	return strings.TrimSpace(out.String())
}

type issue struct {
	Key    string `json:"key"`
	Fields struct {
		Summary string `json:"summary"`
		Updated string `json:"updated"`
		Status  struct {
			Name string `json:"name"`
		} `json:"status"`
		Project struct {
			Key string `json:"key"`
		} `json:"project"`
		Security    *struct{} `json:"security"`
		Description *node     `json:"description"`
		Comment     struct {
			Comments []struct {
				Body       node      `json:"body"`
				Visibility *struct{} `json:"visibility"`
				Public     *bool     `json:"jsdPublic"`
			} `json:"comments"`
		} `json:"comment"`
	} `json:"fields"`
}

func (j *Jira) visible(i issue) bool {
	return issueKey.MatchString(i.Key) && i.Fields.Project.Key == j.Project && i.Fields.Security == nil
}

func (i issue) meta() (Meta, error) {
	updated, err := time.Parse(jiraTime, i.Fields.Updated)
	if err != nil {
		return Meta{}, errors.New("jira issue without an update time")
	}
	return Meta{Path: i.Key + ".md", Version: i.Fields.Updated, ModifiedAt: updated}, nil
}

// List pages through the project; a page that does not say whether it is the last one is an error.
func (j *Jira) List(ctx context.Context) (Listing, error) {
	query := url.Values{
		"jql":        {`project = "` + j.Project + `" ORDER BY key`},
		"fields":     {"updated,project,security"},
		"maxResults": {"100"},
	}
	var out Listing
	seen := map[string]bool{}
	for range maxPages {
		var reply struct {
			Issues *[]issue `json:"issues"`
			Next   string   `json:"nextPageToken"`
			IsLast bool     `json:"isLast"`
		}
		if err := j.required(ctx, "/rest/api/3/search/jql", query, &reply); err != nil {
			return Listing{}, fmt.Errorf("list jira project: %w", err)
		}
		if reply.Issues == nil {
			return Listing{}, errors.New("jira listing has no issues field")
		}
		for _, i := range *reply.Issues {
			if !j.visible(i) {
				continue
			}
			meta, err := i.meta()
			if err != nil {
				return Listing{}, err
			}
			out.Documents = append(out.Documents, meta)
		}
		switch {
		case reply.IsLast:
			return out, nil
		case reply.Next == "" || seen[reply.Next]:
			return Listing{}, errors.New("jira listing is incomplete")
		}
		seen[reply.Next] = true
		query.Set("nextPageToken", reply.Next)
	}
	return Listing{}, errors.New("jira listing does not end")
}

// Read returns one issue with the comments every reader of the project may see.
func (j *Jira) Read(ctx context.Context, path string) (Document, error) {
	key, err := idOf(path, issueKey)
	if err != nil {
		return Document{}, err
	}
	var found issue
	fields := url.Values{"fields": {"summary,description,status,updated,project,security,comment"}}
	if err := j.get(ctx, "/rest/api/3/issue/"+key, fields, &found); err != nil {
		return Document{}, err
	}
	// A moved issue answers under its old key with the new one.
	if found.Key != key || !j.visible(found) {
		return Document{}, ErrNotFound
	}
	meta, err := found.meta()
	if err != nil {
		return Document{}, err
	}
	text := []string{"Status: " + found.Fields.Status.Name}
	if found.Fields.Description != nil {
		text = append(text, found.Fields.Description.String())
	}
	for _, c := range found.Fields.Comment.Comments {
		if c.Visibility == nil && (c.Public == nil || *c.Public) {
			text = append(text, c.Body.String())
		}
	}
	return render(meta, key+": "+found.Fields.Summary, text...)
}
