package actions

import (
	"context"

	"github.com/modelcontextprotocol/go-sdk/mcp"

	"github.com/whoisqen/ai-platform/apps/mcp-servers/internal/auth"
)

// The key of the confirmation dialog among the input requests.
const confirmKey = "confirm"

type draftInput struct {
	System string            `json:"system" jsonschema:"jira, crm or helpdesk"`
	Action string            `json:"action" jsonschema:"create_issue (jira), add_note (crm) or reply (helpdesk)"`
	Fields map[string]string `json:"fields" jsonschema:"create_issue: project, summary, optional description; add_note: customer, note; reply: ticket, text"`
}

type confirmInput struct {
	Code string `json:"code" jsonschema:"code returned by draft_action"`
}

func identity(request *mcp.CallToolRequest) (auth.Identity, bool) {
	if request.Extra == nil {
		return auth.Identity{}, false
	}
	return auth.IdentityFrom(request.Extra.TokenInfo)
}

// Register adds draft_action and confirm_action.
func Register(server *mcp.Server, store *Store) {
	mcp.AddTool(server, &mcp.Tool{Name: "draft_action", Description: "Prepares an action in a work system without changing anything."},
		func(_ context.Context, request *mcp.CallToolRequest, in draftInput) (*mcp.CallToolResult, Draft, error) {
			who, ok := identity(request)
			if !ok {
				return nil, Draft{}, ErrForbidden
			}
			d, err := store.Draft(who, in.System, in.Action, in.Fields)
			return nil, d, err
		})
	mcp.AddTool(server, &mcp.Tool{Name: "confirm_action", Description: "Asks the employee to confirm a draft and writes it only if the employee accepts."},
		func(_ context.Context, request *mcp.CallToolRequest, in confirmInput) (*mcp.CallToolResult, any, error) {
			who, ok := identity(request)
			if !ok {
				return nil, nil, ErrForbidden
			}
			// Answers to the dialog come from the client, never from the tool arguments the model writes.
			answers, state := request.Params.InputResponses, request.Params.RequestState
			if len(answers) == 0 && state == "" {
				d, state, err := store.Ask(who, in.Code)
				if err != nil {
					return nil, nil, err
				}
				return &mcp.CallToolResult{
					InputRequests: mcp.InputRequestMap{confirmKey: &mcp.ElicitParams{
						Message:         message(d),
						RequestedSchema: map[string]any{"type": "object", "properties": map[string]any{}},
					}},
					RequestState: state,
				}, nil, nil
			}
			answer, ok := answers[confirmKey].(*mcp.ElicitResult)
			if ok && answer.Action == "decline" {
				return nil, nil, store.Decline(who, in.Code, state)
			}
			written, err := store.Confirm(who, in.Code, state, ok && answer.Action == "accept")
			if err != nil {
				return nil, nil, err
			}
			return nil, written, nil
		})
}
