package calc

import (
	"context"
	"log/slog"

	"github.com/modelcontextprotocol/go-sdk/mcp"

	"github.com/whoisqen/ai-platform/apps/mcp-servers/internal/auth"
)

type calculateInput struct {
	Expression string `json:"expression" jsonschema:"arithmetic with + - * / ( ) and sum, avg, min, max, abs, round(x, places), pow(x, n); decimal point, no thousands separators"`
}

type readTableInput struct {
	File  string `json:"file" jsonschema:"name of a .csv or .xlsx file that the employee uploaded"`
	Query string `json:"query,omitempty" jsonschema:"empty for structure and totals of the first sheet; clauses separated by ; are sheet=Name, columns=A,B, where=Column>=10 (= != > >= < <=, repeatable), group=Column"`
}

// Register adds calculate and read_table; an empty filesDir means that no file can be read.
func Register(server *mcp.Server, filesDir string) {
	register(server, NewTables(filesDir))
}

func register(server *mcp.Server, tables *Tables) {
	mcp.AddTool(server, &mcp.Tool{Name: "calculate", Description: "Computes an arithmetic expression exactly."},
		func(_ context.Context, _ *mcp.CallToolRequest, in calculateInput) (*mcp.CallToolResult, Result, error) {
			result, err := Calculate(in.Expression)
			return nil, result, err
		})
	mcp.AddTool(server, &mcp.Tool{Name: "read_table", Description: "Returns the structure and totals of an uploaded table, computed by code."},
		func(ctx context.Context, request *mcp.CallToolRequest, in readTableInput) (*mcp.CallToolResult, Table, error) {
			// The owner comes only from the verified token, never from the arguments.
			if request.Extra == nil {
				return nil, Table{}, ErrNotFound
			}
			identity, ok := auth.IdentityFrom(request.Extra.TokenInfo)
			if !ok {
				return nil, Table{}, ErrNotFound
			}
			// A client that goes away must not keep the reading slot.
			ctx, cancel := auth.BindToRequest(ctx)
			defer cancel()
			table, err := tables.Read(ctx, identity.Subject, in.File, in.Query)
			if err != nil {
				slog.Info("table not read", "subject", identity.Subject)
				return nil, Table{}, err
			}
			return nil, table, nil
		})
}
