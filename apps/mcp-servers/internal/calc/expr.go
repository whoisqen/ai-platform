// Package calc computes expressions and table totals by code, so the model does not do arithmetic.
package calc

import (
	"errors"
	"fmt"
	"math/big"
	"strings"
)

// ErrExpression reports an expression that cannot be evaluated.
var ErrExpression = errors.New("invalid_expression")

const (
	maxExpression = 1000
	maxDepth      = 50
	maxLiteral    = 40
	maxBits       = 4096
	maxPlaces     = 12
	maxExact      = 30
)

// Result is the value of an expression together with the numbers it was computed from.
type Result struct {
	Result string   `json:"result"`
	Exact  bool     `json:"exact" jsonschema:"false when the result is rounded to 12 decimal places"`
	Inputs []string `json:"inputs"`
}

type parser struct {
	rest   string
	depth  int
	inputs []string
}

// Calculate evaluates decimal arithmetic without floating point errors.
func Calculate(expression string) (Result, error) {
	if len(expression) > maxExpression {
		return Result{}, invalid("longer than %d bytes", maxExpression)
	}
	p := &parser{rest: expression, inputs: []string{}}
	value, err := p.sum()
	if err != nil {
		return Result{}, err
	}
	if p.peek() != 0 {
		return Result{}, invalid("unexpected input after the expression")
	}
	text, exact := format(value)
	return Result{Result: text, Exact: exact, Inputs: p.inputs}, nil
}

func invalid(message string, args ...any) error {
	return fmt.Errorf("%w: "+message, append([]any{ErrExpression}, args...)...)
}

// format prints a terminating decimal exactly and rounds everything else.
func format(value *big.Rat) (string, bool) {
	if places, exact := value.FloatPrec(); exact && places <= maxExact {
		return value.FloatString(places), true
	}
	text := strings.TrimRight(strings.TrimRight(value.FloatString(maxPlaces), "0"), ".")
	if text == "-0" {
		text = "0"
	}
	return text, false
}

func (p *parser) peek() byte {
	p.rest = strings.TrimLeft(p.rest, " \t\r\n")
	if p.rest == "" {
		return 0
	}
	return p.rest[0]
}

func (p *parser) take(c byte) bool {
	if p.peek() != c {
		return false
	}
	p.rest = p.rest[1:]
	return true
}

func bounded(value *big.Rat) (*big.Rat, error) {
	if value.Num().BitLen()+value.Denom().BitLen() > maxBits {
		return nil, invalid("number is too large")
	}
	return value, nil
}

func (p *parser) sum() (*big.Rat, error) {
	value, err := p.product()
	for err == nil {
		var next *big.Rat
		switch {
		case p.take('+'):
			if next, err = p.product(); err == nil {
				value, err = bounded(new(big.Rat).Add(value, next))
			}
		case p.take('-'):
			if next, err = p.product(); err == nil {
				value, err = bounded(new(big.Rat).Sub(value, next))
			}
		default:
			return value, nil
		}
	}
	return nil, err
}

func (p *parser) product() (*big.Rat, error) {
	value, err := p.unary()
	for err == nil {
		var next *big.Rat
		switch {
		case p.take('*'):
			if next, err = p.unary(); err == nil {
				value, err = bounded(new(big.Rat).Mul(value, next))
			}
		case p.take('/'):
			if next, err = p.unary(); err == nil {
				if next.Sign() == 0 {
					return nil, invalid("division by zero")
				}
				value, err = bounded(new(big.Rat).Quo(value, next))
			}
		default:
			return value, nil
		}
	}
	return nil, err
}

// unary is on every recursive path, so the depth is limited here.
func (p *parser) unary() (*big.Rat, error) {
	p.depth++
	defer func() { p.depth-- }()
	if p.depth > maxDepth {
		return nil, invalid("nested too deeply")
	}
	switch {
	case p.take('+'):
		return p.unary()
	case p.take('-'):
		value, err := p.unary()
		if err != nil {
			return nil, err
		}
		return new(big.Rat).Neg(value), nil
	case p.take('('):
		value, err := p.sum()
		if err != nil {
			return nil, err
		}
		if !p.take(')') {
			return nil, invalid("missing )")
		}
		return value, nil
	}
	if c := p.peek(); c >= 'a' && c <= 'z' {
		return p.function()
	}
	return p.number()
}

func (p *parser) digits(from int) int {
	for from < len(p.rest) && p.rest[from] >= '0' && p.rest[from] <= '9' {
		from++
	}
	return from
}

func (p *parser) number() (*big.Rat, error) {
	p.peek()
	end := p.digits(0)
	if end == 0 {
		return nil, invalid("a number is expected")
	}
	if end < len(p.rest) && p.rest[end] == '.' {
		fraction := p.digits(end + 1)
		if fraction == end+1 {
			return nil, invalid("digits are expected after the decimal point")
		}
		end = fraction
	}
	if end > maxLiteral {
		return nil, invalid("number is longer than %d characters", maxLiteral)
	}
	literal := p.rest[:end]
	p.rest = p.rest[end:]
	p.inputs = append(p.inputs, literal)
	// Digits and one point only: SetString cannot see an exponent or a base prefix.
	value, ok := new(big.Rat).SetString(literal)
	if !ok {
		return nil, invalid("bad number")
	}
	return value, nil
}

func (p *parser) function() (*big.Rat, error) {
	end := 0
	for end < len(p.rest) && p.rest[end] >= 'a' && p.rest[end] <= 'z' {
		end++
	}
	name := p.rest[:end]
	p.rest = p.rest[end:]
	if !p.take('(') {
		return nil, invalid("unknown name; functions are sum, avg, min, max, abs, round, pow")
	}
	var args []*big.Rat
	for {
		value, err := p.sum()
		if err != nil {
			return nil, err
		}
		args = append(args, value)
		if p.take(')') {
			break
		}
		if !p.take(',') {
			return nil, invalid("missing )")
		}
	}
	return apply(name, args)
}

func apply(name string, args []*big.Rat) (*big.Rat, error) {
	switch name {
	case "sum", "avg":
		total := new(big.Rat)
		for _, a := range args {
			total.Add(total, a)
		}
		if name == "avg" {
			total.Quo(total, big.NewRat(int64(len(args)), 1))
		}
		return bounded(total)
	case "min", "max":
		best := args[0]
		for _, a := range args[1:] {
			if (name == "min") == (a.Cmp(best) < 0) {
				best = a
			}
		}
		return best, nil
	case "abs":
		if len(args) == 1 {
			return new(big.Rat).Abs(args[0]), nil
		}
	case "round":
		if len(args) == 1 {
			args = append(args, new(big.Rat))
		}
		if len(args) == 2 {
			places, ok := integer(args[1], 0, maxPlaces)
			if !ok {
				return nil, invalid("round takes 0 to %d places", maxPlaces)
			}
			value, _ := new(big.Rat).SetString(args[0].FloatString(places))
			return value, nil
		}
	case "pow":
		if len(args) == 2 {
			return power(args[0], args[1])
		}
	default:
		return nil, invalid("unknown function; use sum, avg, min, max, abs, round, pow")
	}
	return nil, invalid("wrong number of arguments for %s", name)
}

func integer(value *big.Rat, low, high int) (int, bool) {
	if !value.IsInt() || !value.Num().IsInt64() {
		return 0, false
	}
	n := value.Num().Int64()
	return int(n), n >= int64(low) && n <= int64(high)
}

func power(base, exponent *big.Rat) (*big.Rat, error) {
	n, ok := integer(exponent, -1000, 1000)
	if !ok {
		return nil, invalid("pow takes an integer exponent from -1000 to 1000")
	}
	if n < 0 && base.Sign() == 0 {
		return nil, invalid("division by zero")
	}
	size := max(n, -n)
	// Checked before computing, so a huge power costs nothing.
	if max(base.Num().BitLen(), base.Denom().BitLen())*size > maxBits {
		return nil, invalid("number is too large")
	}
	times := big.NewInt(int64(size))
	num := new(big.Int).Exp(base.Num(), times, nil)
	denom := new(big.Int).Exp(base.Denom(), times, nil)
	if n < 0 {
		num, denom = denom, num
	}
	return bounded(new(big.Rat).SetFrac(num, denom))
}
