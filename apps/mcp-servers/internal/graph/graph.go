// Package graph answers what depends on an entity, showing only what the employee's groups may read.
package graph

import (
	"bytes"
	"cmp"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"slices"
	"strings"
	"time"
)

const (
	maxDepth  = 3
	maxNodes  = 200
	maxRows   = 1000
	maxEntity = 200
	maxReply  = 16 << 20
)

var (
	errUnavailable = errors.New("unavailable")
	errQuery       = errors.New("invalid_query")
	errNotFound    = errors.New("not_found")

	// Link kinds written by the indexer.
	relations = []string{"calls", "about", "for"}
)

const (
	columns = `n.id, n.kind, n.name, n.owner, n.source, n.groups`

	findStatement = `MATCH (n:Entity)
WHERE (n.id = $entity OR toLower(n.name) = toLower($entity)) AND any(g IN n.groups WHERE g IN $groups)
RETURN ` + columns + ` ORDER BY n.id LIMIT $limit`

	// Hidden links and nodes are filtered here, so nothing behind them is ever reached.
	stepStatement = `MATCH (n:Entity)-[r:LINK]->(t:Entity)
WHERE t.id IN $ids AND ($relation = '' OR r.kind = $relation)
AND any(g IN r.groups WHERE g IN $groups) AND any(g IN n.groups WHERE g IN $groups)
RETURN ` + columns + `, r.kind, t.id, r.groups ORDER BY n.id, t.id, r.kind LIMIT $limit`
)

// Config points at Neo4j; an empty URL makes the tool unavailable.
type Config struct {
	URL, User, Password string
}

// Querier reads the graph written by the indexer.
type Querier struct {
	config Config
	client *http.Client
}

// New checks the configuration.
func New(c Config) (*Querier, error) {
	if c.URL != "" && (c.User == "" || c.Password == "") {
		return nil, errors.New("a Neo4j URL needs a user and a password")
	}
	return &Querier{config: c, client: &http.Client{Timeout: 10 * time.Second}}, nil
}

// Node is one entity; Distance is the number of links from the asked one.
type Node struct {
	ID       string `json:"id"`
	Kind     string `json:"kind"`
	Name     string `json:"name"`
	Owner    string `json:"owner,omitempty"`
	Source   string `json:"source"`
	Distance int    `json:"distance"`
}

// Relation reads as "from calls to".
type Relation struct {
	From     string `json:"from"`
	Relation string `json:"relation"`
	To       string `json:"to"`
}

// Response holds the visible part of the graph only; Truncated says the visible part was cut.
type Response struct {
	Nodes     []Node     `json:"nodes"`
	Relations []Relation `json:"relations"`
	Owners    []string   `json:"owners"`
	Truncated bool       `json:"truncated"`
}

// rows runs one statement in read mode; errors never include the data.
func (q *Querier) rows(ctx context.Context, statement string, parameters map[string]any) ([][]json.RawMessage, error) {
	data, err := json.Marshal(map[string]any{"statement": statement, "parameters": parameters, "accessMode": "Read"})
	if err != nil {
		return nil, fmt.Errorf("encode statement: %w", err)
	}
	request, err := http.NewRequestWithContext(ctx, http.MethodPost,
		strings.TrimRight(q.config.URL, "/")+"/db/neo4j/query/v2", bytes.NewReader(data))
	if err != nil {
		return nil, errors.New("invalid address")
	}
	request.Header.Set("Content-Type", "application/json")
	request.SetBasicAuth(q.config.User, q.config.Password)
	response, err := q.client.Do(request)
	if err != nil {
		return nil, err
	}
	defer response.Body.Close()
	var reply struct {
		Data struct {
			Values [][]json.RawMessage `json:"values"`
		} `json:"data"`
		Errors []struct {
			Code string `json:"code"`
		} `json:"errors"`
	}
	decodeErr := json.NewDecoder(io.LimitReader(response.Body, maxReply)).Decode(&reply)
	switch {
	case len(reply.Errors) > 0:
		return nil, errors.New(reply.Errors[0].Code)
	case response.StatusCode != http.StatusOK && response.StatusCode != http.StatusAccepted:
		return nil, fmt.Errorf("status %d", response.StatusCode)
	case decodeErr != nil:
		return nil, errors.New("response is not valid JSON")
	}
	return reply.Data.Values, nil
}

// decode reads one row into the targets.
func decode(row []json.RawMessage, targets ...any) error {
	if len(row) != len(targets) {
		return errors.New("unexpected row")
	}
	for i, target := range targets {
		if err := json.Unmarshal(row[i], target); err != nil {
			return errors.New("unexpected value")
		}
	}
	return nil
}

func allowed(have, groups []string) bool {
	return slices.ContainsFunc(have, func(g string) bool { return slices.Contains(groups, g) })
}

// Query returns what depends on or refers to the entity, up to depth links away; groups come from the token.
func (q *Querier) Query(ctx context.Context, groups []string, entity, relation string, depth int) (Response, error) {
	entity = strings.TrimSpace(entity)
	if entity == "" || len(entity) > maxEntity || relation != "" && !slices.Contains(relations, relation) {
		return Response{}, errQuery
	}
	if q.config.URL == "" || len(groups) == 0 {
		return Response{}, errUnavailable
	}
	response, err := q.walk(ctx, groups, entity, relation, min(max(depth, 1), maxDepth))
	if err != nil {
		slog.Error("graph unavailable", "error", err)
		return Response{}, errUnavailable
	}
	// A closed entity answers like a missing one.
	if len(response.Nodes) == 0 {
		return Response{}, errNotFound
	}
	return response, nil
}

func (q *Querier) walk(ctx context.Context, groups []string, entity, relation string, depth int) (Response, error) {
	out := Response{Nodes: []Node{}, Relations: []Relation{}, Owners: []string{}}
	seen := map[string]bool{}
	var frontier []string
	// add keeps a new node unless the answer is full, and reports whether the node is in the answer.
	add := func(n Node) bool {
		if seen[n.ID] {
			return true
		}
		if len(out.Nodes) == maxNodes {
			out.Truncated = true
			return false
		}
		seen[n.ID] = true
		out.Nodes = append(out.Nodes, n)
		frontier = append(frontier, n.ID)
		return true
	}

	found, err := q.rows(ctx, findStatement, map[string]any{"entity": entity, "groups": groups, "limit": maxNodes})
	if err != nil {
		return out, err
	}
	for _, row := range found {
		var n Node
		var have []string
		if err := decode(row, &n.ID, &n.Kind, &n.Name, &n.Owner, &n.Source, &have); err != nil {
			return out, err
		}
		// Checked again so that a fault in the store or the statement cannot reach the answer.
		if allowed(have, groups) {
			add(n)
		}
	}

	linked := map[Relation]bool{}
	for distance := 1; distance <= depth && len(frontier) > 0; distance++ {
		targets := frontier
		frontier = nil
		rows, err := q.rows(ctx, stepStatement,
			map[string]any{"ids": targets, "relation": relation, "groups": groups, "limit": maxRows + 1})
		if err != nil {
			return out, err
		}
		for i, row := range rows {
			n := Node{Distance: distance}
			var have, linkGroups []string
			var link Relation
			if err := decode(row, &n.ID, &n.Kind, &n.Name, &n.Owner, &n.Source, &have, &link.Relation, &link.To, &linkGroups); err != nil {
				return out, err
			}
			if !allowed(have, groups) || !allowed(linkGroups, groups) || !seen[link.To] {
				continue
			}
			// Counted after the filter, so hidden rows never show in the answer.
			if i == maxRows {
				out.Truncated = true
				break
			}
			link.From = n.ID
			if add(n) && !linked[link] {
				linked[link] = true
				out.Relations = append(out.Relations, link)
			}
		}
	}

	slices.SortFunc(out.Nodes, func(a, b Node) int {
		return cmp.Or(cmp.Compare(a.Distance, b.Distance), cmp.Compare(a.ID, b.ID))
	})
	for _, n := range out.Nodes {
		if n.Owner != "" {
			out.Owners = append(out.Owners, n.Owner)
		}
	}
	slices.Sort(out.Owners)
	out.Owners = slices.Compact(out.Owners)
	return out, nil
}
