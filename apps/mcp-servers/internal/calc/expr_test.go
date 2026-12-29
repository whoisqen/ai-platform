package calc

import (
	"errors"
	"slices"
	"strings"
	"testing"
)

func TestCalculate(t *testing.T) {
	cases := []struct {
		expression, result string
		exact              bool
		inputs             []string
	}{
		{"0.1+0.2", "0.3", true, []string{"0.1", "0.2"}},
		{"2+3*4", "14", true, []string{"2", "3", "4"}},
		{"(2+3)*4", "20", true, []string{"2", "3", "4"}},
		{"10-4-3", "3", true, []string{"10", "4", "3"}},
		{"-3 * -(2 + 1)", "9", true, []string{"3", "2", "1"}},
		{"010 + 1", "11", true, []string{"010", "1"}},
		{"10/4", "2.5", true, []string{"10", "4"}},
		{"1/3", "0.333333333333", false, []string{"1", "3"}},
		{"2/3*3", "2", true, []string{"2", "3", "3"}},
		{"123456789012345.67 * 100", "12345678901234567", true, []string{"123456789012345.67", "100"}},
		{"sum(1, 2, 3.5)", "6.5", true, []string{"1", "2", "3.5"}},
		{"avg(1, 2)", "1.5", true, []string{"1", "2"}},
		{"min(4, -2, 7) + max(4, 7)", "5", true, []string{"4", "2", "7", "4", "7"}},
		{"abs(1 - 5)", "4", true, []string{"1", "5"}},
		{"round(2.345, 2)", "2.35", true, []string{"2.345", "2"}},
		{"round(-2.5)", "-3", true, []string{"2.5"}},
		{"1000 * pow(1.1, 3)", "1331", true, []string{"1000", "1.1", "3"}},
		{"pow(2, -2)", "0.25", true, []string{"2", "2"}},
		{"0 - 0.0000000000001", "-0.0000000000001", true, []string{"0", "0.0000000000001"}},
	}
	for _, c := range cases {
		got, err := Calculate(c.expression)
		if err != nil {
			t.Errorf("%q: %v", c.expression, err)
			continue
		}
		if got.Result != c.result || got.Exact != c.exact || !slices.Equal(got.Inputs, c.inputs) {
			t.Errorf("%q: got %+v, want %s exact=%v inputs=%v", c.expression, got, c.result, c.exact, c.inputs)
		}
	}
}

func TestCalculateRejects(t *testing.T) {
	cases := []string{
		"", "   ", "1+", "(1", "1)", "1 2", "a+1", "exec(1)", "sum()", "abs(1,2)", "round(1, 1.5)", "round(1, 99)",
		"1/0", "1/(2-2)", "pow(0,-1)", "pow(2, 0.5)", "2^3", "5%2", "1e9", "1e999999999", ".5", "1.", "1,5",
		"pow(9, 1000000000)", "pow(pow(pow(9, 100), 100), 100)",
		strings.Repeat("9", 100), strings.Repeat("(", 200) + "1" + strings.Repeat(")", 200),
		strings.Repeat("-", 200) + "1", "1" + strings.Repeat("+1", 2000),
		strings.TrimSuffix(strings.Repeat(strings.Repeat("9", 40)+"*", 20), "*") + "*" +
			strings.TrimSuffix(strings.Repeat(strings.Repeat("9", 40)+"*", 20), "*"),
	}
	for _, expression := range cases {
		if got, err := Calculate(expression); !errors.Is(err, ErrExpression) {
			t.Errorf("%.60q: got %+v, %v, want ErrExpression", expression, got, err)
		}
	}
}
