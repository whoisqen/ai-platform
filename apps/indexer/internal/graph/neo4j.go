package graph

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"strings"
	"time"
)

const index = `CREATE INDEX entity_id IF NOT EXISTS FOR (n:Entity) ON (n.id)`

// One statement is one transaction, so readers see the old graph or the new one.
const replace = `CALL () { MATCH (n:Entity) DETACH DELETE n }
CALL () { UNWIND $nodes AS row CREATE (n:Entity) SET n = row }
CALL () { UNWIND $links AS l MATCH (a:Entity {id: l.from}) MATCH (b:Entity {id: l.to}) CREATE (a)-[:LINK {kind: l.kind, groups: l.groups}]->(b) }
RETURN 1`

// Neo4j writes through the HTTP Query API.
type Neo4j struct {
	URL, User, Password string
	Client              *http.Client
}

// run executes one statement; errors carry the Neo4j code only, never the data.
func (n *Neo4j) run(ctx context.Context, statement string, parameters map[string]any) error {
	data, err := json.Marshal(map[string]any{"statement": statement, "parameters": parameters})
	if err != nil {
		return fmt.Errorf("encode statement: %w", err)
	}
	request, err := http.NewRequestWithContext(ctx, http.MethodPost,
		strings.TrimRight(n.URL, "/")+"/db/neo4j/query/v2", bytes.NewReader(data))
	if err != nil {
		return errors.New("neo4j: invalid address")
	}
	request.Header.Set("Content-Type", "application/json")
	request.SetBasicAuth(n.User, n.Password)
	client := n.Client
	if client == nil {
		client = &http.Client{Timeout: 2 * time.Minute}
	}
	response, err := client.Do(request)
	if err != nil {
		return fmt.Errorf("neo4j: %w", err)
	}
	defer response.Body.Close()
	var reply struct {
		Errors []struct {
			Code string `json:"code"`
		} `json:"errors"`
	}
	decodeErr := json.NewDecoder(io.LimitReader(response.Body, MaxBytes)).Decode(&reply)
	switch {
	case len(reply.Errors) > 0:
		return fmt.Errorf("neo4j: %s", reply.Errors[0].Code)
	case response.StatusCode != http.StatusOK && response.StatusCode != http.StatusAccepted:
		return fmt.Errorf("neo4j: status %d", response.StatusCode)
	case decodeErr != nil:
		return errors.New("neo4j: response is not valid JSON")
	}
	return nil
}

// Replace swaps the whole graph.
func (n *Neo4j) Replace(ctx context.Context, g Graph) error {
	if err := n.run(ctx, index, nil); err != nil {
		return err
	}
	if g.Nodes == nil {
		g.Nodes = []Node{}
	}
	if g.Links == nil {
		g.Links = []Link{}
	}
	return n.run(ctx, replace, map[string]any{"nodes": g.Nodes, "links": g.Links})
}
