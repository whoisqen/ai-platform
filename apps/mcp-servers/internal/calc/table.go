package calc

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"math/big"
	"os"
	"path"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"
)

// Errors returned to the caller; none of them carries file contents.
var (
	ErrNotFound    = errors.New("not_found")
	ErrQuery       = errors.New("invalid_query")
	ErrFormat      = errors.New("unsupported_format")
	ErrTooLarge    = errors.New("file_too_large")
	ErrTimeout     = errors.New("timeout")
	ErrUnavailable = errors.New("unavailable")
)

const (
	// MaxFileSize is the Excel and CSV limit from contracts/file-limits.md.
	MaxFileSize = 100 << 20

	maxColumns = 200
	maxGroups  = 100
	maxCells   = 2000
	maxName    = 100
	maxSheets  = 50
	parallel   = 1
	// A read that takes longer frees the slot with a timeout.
	deadline = 2 * time.Minute
	// maxRecord bounds one CSV record before it is parsed.
	maxRecord = 1 << 20
)

// Column holds the totals of one column.
type Column struct {
	Name    string `json:"name"`
	Numeric int    `json:"numeric" jsonschema:"cells counted in the totals"`
	Skipped int    `json:"skipped" jsonschema:"non-empty cells that are not numbers and are not in the totals"`
	Empty   int    `json:"empty"`
	Sum     string `json:"sum,omitempty"`
	Min     string `json:"min,omitempty"`
	Max     string `json:"max,omitempty"`
	Average string `json:"average,omitempty" jsonschema:"rounded to 12 decimal places when it does not terminate"`
}

// Group holds the totals of the rows with one value of the grouping column.
type Group struct {
	Key     string   `json:"key"`
	Rows    int      `json:"rows"`
	Columns []Column `json:"columns"`
}

// Table is the structure and totals of a sheet.
type Table struct {
	Sheets         []string `json:"sheets,omitempty"`
	SheetCount     int      `json:"sheet_count,omitempty"`
	Sheet          string   `json:"sheet,omitempty"`
	Rows           int      `json:"rows"`
	MatchedRows    int      `json:"matched_rows"`
	UnreadableRows int      `json:"unreadable_rows,omitempty" jsonschema:"rows where a numeric condition met a value that is not a number, so matched_rows and totals may be incomplete"`
	IgnoredCells   int      `json:"ignored_cells,omitempty" jsonschema:"non-empty cells to the right of the header"`
	Columns        []Column `json:"columns"`
	Groups         []Group  `json:"groups,omitempty"`
}

// Tables reads the files that employees uploaded.
type Tables struct {
	timeout time.Duration
	root    string
	slots   chan struct{}
}

// NewTables reads from root, where each owner has the directory OwnerDir(subject).
func NewTables(root string) *Tables {
	return &Tables{root: root, timeout: deadline, slots: make(chan struct{}, parallel)}
}

// OwnerDir is the directory of the files of the token subject.
func OwnerDir(subject string) string {
	sum := sha256.Sum256([]byte(subject))
	return hex.EncodeToString(sum[:])
}

// Read summarises a file of the subject; any other file is ErrNotFound.
func (t *Tables) Read(ctx context.Context, subject, file, query string) (table Table, err error) {
	plan, planErr := parseQuery(query)
	ctx, cancel := context.WithTimeout(ctx, t.timeout)
	defer cancel()
	defer func() {
		if errors.Is(err, context.DeadlineExceeded) {
			err = fmt.Errorf("%w: reading took too long", ErrTimeout)
		}
	}()
	select {
	case t.slots <- struct{}{}:
		defer func() { <-t.slots }()
	case <-ctx.Done():
		return Table{}, ctx.Err()
	}
	source, err := t.open(subject, file)
	if err != nil {
		return Table{}, err
	}
	defer source.Close()
	if planErr != nil {
		return Table{}, planErr
	}
	info, err := source.Stat()
	if err != nil || !info.Mode().IsRegular() {
		return Table{}, ErrNotFound
	}
	if info.Size() > MaxFileSize {
		return Table{}, fmt.Errorf("%w: the limit is 100 MB", ErrTooLarge)
	}
	if err := ctx.Err(); err != nil {
		return Table{}, err
	}
	// The workbook library may panic on a damaged file.
	defer func() {
		if recover() != nil {
			table, err = Table{}, fmt.Errorf("%w: the file is damaged", ErrFormat)
		}
	}()
	data := io.LimitReader(source, MaxFileSize)
	switch strings.ToLower(path.Ext(file)) {
	case ".csv":
		return readCSV(ctx, data, plan)
	case ".xlsx":
		return readWorkbook(ctx, data, plan)
	default:
		return Table{}, fmt.Errorf("%w: only .csv and .xlsx are read", ErrFormat)
	}
}

func (t *Tables) open(subject, file string) (*os.File, error) {
	if t.root == "" || subject == "" || file == "" || strings.HasPrefix(file, ".") || strings.ContainsAny(file, "/\\\x00") {
		return nil, ErrNotFound
	}
	root, err := os.OpenRoot(t.root)
	if err != nil {
		return nil, ErrNotFound
	}
	defer root.Close()
	directory := OwnerDir(subject)
	if info, err := root.Lstat(directory); err != nil || !info.IsDir() {
		return nil, ErrNotFound
	}
	// A root of the owner's directory, so a link cannot lead to another owner.
	own, err := root.OpenRoot(directory)
	if err != nil {
		return nil, ErrNotFound
	}
	defer own.Close()
	if info, err := own.Lstat(file); err != nil || !info.Mode().IsRegular() {
		return nil, ErrNotFound
	}
	opened, err := own.OpenFile(file, os.O_RDONLY|syscall.O_NONBLOCK, 0)
	if err != nil {
		return nil, ErrNotFound
	}
	return opened, nil
}

type condition struct{ column, operator, value string }

type query struct {
	sheet, group string
	columns      []string
	where        []condition
}

var operators = []string{"!=", ">=", "<=", "=", ">", "<"}

func badQuery(message string, args ...any) error {
	return fmt.Errorf("%w: "+message, append([]any{ErrQuery}, args...)...)
}

func parseQuery(text string) (query, error) {
	var q query
	if len(text) > maxExpression {
		return q, badQuery("longer than %d bytes", maxExpression)
	}
	for _, clause := range strings.Split(text, ";") {
		if clause = strings.TrimSpace(clause); clause == "" {
			continue
		}
		key, value, _ := strings.Cut(clause, "=")
		value = strings.TrimSpace(value)
		switch strings.TrimSpace(key) {
		case "sheet":
			q.sheet = value
		case "group":
			q.group = value
		case "columns":
			for _, name := range strings.Split(value, ",") {
				q.columns = append(q.columns, strings.TrimSpace(name))
			}
		case "where":
			c, err := parseCondition(value)
			if err != nil {
				return q, err
			}
			q.where = append(q.where, c)
		default:
			return q, badQuery("clauses are sheet=, columns=, where=, group=, separated by ;")
		}
	}
	return q, nil
}

func parseCondition(text string) (condition, error) {
	for i := range text {
		for _, operator := range operators {
			if !strings.HasPrefix(text[i:], operator) {
				continue
			}
			c := condition{strings.TrimSpace(text[:i]), operator, strings.TrimSpace(text[i+len(operator):])}
			if operator != "=" && operator != "!=" && parseNumber(c.value, noComma) == nil && parseNumber(c.value, anyComma) == nil {
				return c, badQuery("%s compares numbers only", operator)
			}
			return c, nil
		}
	}
	return condition{}, badQuery("where needs one of = != > >= < <=")
}

var spaces = strings.NewReplacer("\u00a0", " ", "\u202f", " ")

// commaRule says whether a comma is a decimal separator.
type commaRule int

const (
	noComma commaRule = iota
	// safeComma refuses a comma that may separate thousands, as in "1,234".
	safeComma
	anyComma
)

var (
	thousands    = regexp.MustCompile(`^[+-]?[1-9]\d{0,2},\d{3}$`)
	dotThousands = regexp.MustCompile(`^[+-]?[1-9]\d{0,2}\.\d{3}$`)
)

// parseNumber reads a plain decimal.
func parseNumber(text string, comma commaRule) *big.Rat {
	if len(text) == 0 || len(text) > maxLiteral {
		return nil
	}
	if comma == safeComma && thousands.MatchString(text) || comma == anyComma && dotThousands.MatchString(text) {
		return nil
	}
	digits := strings.TrimLeft(text, "+-")
	if len(text)-len(digits) > 1 {
		return nil
	}
	separators := "."
	if comma != noComma {
		separators = ".,"
	}
	whole, fraction := digits, ""
	if i := strings.IndexAny(digits, separators); i >= 0 {
		whole, fraction = digits[:i], digits[i+1:]
		if fraction == "" || !isDigits(fraction) {
			return nil
		}
	}
	// Spaces separate thousands: groups of exactly three digits.
	groups := strings.Split(spaces.Replace(whole), " ")
	for i, group := range groups {
		if !isDigits(group) || len(groups) > 1 && (i == 0 && len(group) > 3 || i > 0 && len(group) != 3) {
			return nil
		}
	}
	plain := strings.Join(groups, "")
	if fraction != "" {
		plain += "." + fraction
	}
	value, ok := new(big.Rat).SetString(plain)
	if !ok {
		return nil
	}
	if strings.HasPrefix(text, "-") {
		value.Neg(value)
	}
	return value
}

func isDigits(text string) bool {
	return text != "" && strings.Trim(text, "0123456789") == ""
}

// cell is a value as displayed and, if it is a number, its exact value.
type cell struct {
	text   string
	number *big.Rat
}

type totals struct {
	numeric, skipped, empty int
	sum, low, high          *big.Rat
}

func (t *totals) add(c cell) {
	switch {
	case c.number != nil:
		t.numeric++
		if t.sum == nil {
			t.sum, t.low, t.high = new(big.Rat), c.number, c.number
		}
		t.sum.Add(t.sum, c.number)
		if c.number.Cmp(t.low) < 0 {
			t.low = c.number
		}
		if c.number.Cmp(t.high) > 0 {
			t.high = c.number
		}
	case c.text == "":
		t.empty++
	default:
		t.skipped++
	}
}

type group struct {
	rows    int
	columns []totals
}

// summary consumes the rows of a sheet one by one, the first non-empty row being the header.
type summary struct {
	plan       query
	names      []string
	chosen     []int
	filters    []int
	groupBy    int
	all        group
	groups     map[string]*group
	rows       int
	ignored    int
	unreadable int
}

func (s *summary) header(cells []cell) error {
	if len(cells) > maxColumns {
		return fmt.Errorf("%w: more than %d columns", ErrTooLarge, maxColumns)
	}
	used := map[string]bool{}
	for i, c := range cells {
		name := shorten(c.text)
		if name == "" {
			name = "column_" + strconv.Itoa(i+1)
		}
		for base, n := name, 2; used[name]; n++ {
			name = base + "_" + strconv.Itoa(n)
		}
		used[name] = true
		s.names = append(s.names, name)
	}
	find := func(name string) (int, error) {
		if i := slices.Index(s.names, name); i >= 0 {
			return i, nil
		}
		return 0, badQuery("unknown column; columns are %s", strings.Join(s.names, ", "))
	}
	for _, name := range s.plan.columns {
		i, err := find(name)
		if err != nil {
			return err
		}
		s.chosen = append(s.chosen, i)
	}
	if len(s.chosen) == 0 {
		for i := range s.names {
			s.chosen = append(s.chosen, i)
		}
	}
	for _, c := range s.plan.where {
		i, err := find(c.column)
		if err != nil {
			return err
		}
		s.filters = append(s.filters, i)
	}
	if s.plan.group != "" {
		i, err := find(s.plan.group)
		if err != nil {
			return err
		}
		s.groupBy, s.groups = i, map[string]*group{}
	}
	s.all.columns = make([]totals, len(s.chosen))
	return nil
}

// add takes a row; comma says how to read the numbers written in the conditions.
func (s *summary) add(cells []cell, comma commaRule) error {
	if !slices.ContainsFunc(cells, func(c cell) bool { return c.text != "" }) {
		return nil
	}
	if s.names == nil {
		// A condition that cannot be read in this format would silently match nothing.
		for _, c := range s.plan.where {
			if c.operator != "=" && c.operator != "!=" && parseNumber(c.value, comma) == nil {
				return badQuery("write the number after %s with a decimal point", c.operator)
			}
		}
		return s.header(cells)
	}
	s.rows++
	for _, c := range cells[min(len(cells), len(s.names)):] {
		if c.text != "" {
			s.ignored++
		}
	}
	at := func(i int) cell {
		if i < len(cells) {
			return cells[i]
		}
		return cell{}
	}
	for i, c := range s.plan.where {
		if found := at(s.filters[i]); found.number == nil && found.text != "" && found.text != c.value && parseNumber(c.value, comma) != nil {
			s.unreadable++
			break
		}
	}
	for i, c := range s.plan.where {
		if !matches(at(s.filters[i]), c, comma) {
			return nil
		}
	}
	targets := []*group{&s.all}
	if s.groups != nil {
		key := at(s.groupBy).text
		g := s.groups[key]
		if g == nil {
			if len(s.groups) == maxGroups || (len(s.groups)+1)*len(s.chosen) > maxCells {
				return badQuery("too many groups; add where= or list fewer columns=")
			}
			g = &group{columns: make([]totals, len(s.chosen))}
			s.groups[key] = g
		}
		targets = append(targets, g)
	}
	for _, g := range targets {
		g.rows++
		for i, column := range s.chosen {
			g.columns[i].add(at(column))
		}
	}
	return nil
}

func matches(c cell, want condition, comma commaRule) bool {
	// The same text is equal even when the number lost digits, as long identifiers do.
	if c.text == want.value && (want.operator == "=" || want.operator == "!=") {
		return want.operator == "="
	}
	number := parseNumber(want.value, comma)
	if c.number != nil && number != nil {
		order := c.number.Cmp(number)
		switch want.operator {
		case "=":
			return order == 0
		case "!=":
			return order != 0
		case ">":
			return order > 0
		case ">=":
			return order >= 0
		case "<":
			return order < 0
		default:
			return order <= 0
		}
	}
	switch want.operator {
	case "=":
		return c.text == want.value
	case "!=":
		return c.text != want.value
	}
	return false
}

func (s *summary) columns(values []totals) []Column {
	out := make([]Column, len(values))
	for i, t := range values {
		out[i] = Column{Name: s.names[s.chosen[i]], Numeric: t.numeric, Skipped: t.skipped, Empty: t.empty}
		if t.numeric == 0 {
			continue
		}
		out[i].Sum, _ = format(t.sum)
		out[i].Min, _ = format(t.low)
		out[i].Max, _ = format(t.high)
		out[i].Average, _ = format(new(big.Rat).Quo(t.sum, big.NewRat(int64(t.numeric), 1)))
	}
	return out
}

func (s *summary) table() (Table, error) {
	if s.names == nil {
		return Table{}, fmt.Errorf("%w: the table is empty", ErrFormat)
	}
	table := Table{Rows: s.rows, MatchedRows: s.all.rows, IgnoredCells: s.ignored, UnreadableRows: s.unreadable, Columns: s.columns(s.all.columns)}
	keys := make([]string, 0, len(s.groups))
	for key := range s.groups {
		keys = append(keys, key)
	}
	slices.Sort(keys)
	for _, key := range keys {
		g := s.groups[key]
		table.Groups = append(table.Groups, Group{Key: shorten(key), Rows: g.rows, Columns: s.columns(g.columns)})
	}
	return table, nil
}

func shorten(text string) string {
	if runes := []rune(text); len(runes) > maxName {
		return string(runes[:maxName])
	}
	return text
}
