package calc

import (
	"bufio"
	"context"
	"encoding/csv"
	"errors"
	"fmt"
	"io"
	"math/big"
	"os"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"unicode"
	"unicode/utf8"

	"github.com/xuri/excelize/v2"
)

const (
	sniffSize = 64 << 10
	maxUnzip  = 1 << 30
	// Larger sheets and shared strings are unpacked to disk.
	maxInMemory = 1 << 20
	checkRows   = 1000
)

// delimiter picks the separator that is most frequent outside quotes in the first non-empty line.
func delimiter(sample string) rune {
	line, _, _ := strings.Cut(strings.TrimLeft(sample, "\r\n"), "\n")
	counts := map[rune]int{}
	quoted := false
	for _, r := range line {
		if r == '"' {
			quoted = !quoted
		} else if !quoted {
			counts[r]++
		}
	}
	best := ','
	for _, r := range []rune{';', '\t'} {
		if counts[r] > counts[best] {
			best = r
		}
	}
	return best
}

func readCSV(ctx context.Context, data io.Reader, plan query) (Table, error) {
	if plan.sheet != "" {
		return Table{}, badQuery("a CSV file has no sheets")
	}
	buffered := bufio.NewReaderSize(data, sniffSize)
	if mark, _ := buffered.Peek(3); string(mark) == "\ufeff" {
		_, _ = buffered.Discard(3)
	}
	sample, _ := buffered.Peek(sniffSize)
	reader := csv.NewReader(buffered)
	reader.Comma = delimiter(string(sample))
	reader.FieldsPerRecord = -1
	reader.ReuseRecord = true
	// "1,234" may mean a thousand or a fraction: only a semicolon file settles that.
	comma := noComma
	switch reader.Comma {
	case ';':
		comma = anyComma
	case '\t':
		comma = safeComma
	}
	s := &summary{plan: plan}
	var cells []cell
	for n := 0; ; n++ {
		if n%checkRows == 0 && ctx.Err() != nil {
			return Table{}, ctx.Err()
		}
		record, err := reader.Read()
		if errors.Is(err, io.EOF) {
			return s.table()
		}
		if err != nil {
			return Table{}, fmt.Errorf("%w: broken CSV", ErrFormat)
		}
		cells = cells[:0]
		for _, value := range record {
			if !utf8.ValidString(value) {
				return Table{}, fmt.Errorf("%w: save the file as UTF-8", ErrFormat)
			}
			value = strings.TrimSpace(value)
			cells = append(cells, cell{value, parseNumber(value, comma)})
		}
		if err := s.add(cells, comma); err != nil {
			return Table{}, err
		}
	}
}

var stored = regexp.MustCompile(`^-?\d+(\.\d+)?([Ee][+-]?\d+)?$`)

// The digits of a displayed number, with its separators and a short exponent.
var digits = regexp.MustCompile(`\d+(?:[, \x{a0}\x{202f}.]\d+)*(?:[Ee][+-]?\d{1,3})?`)

var grouped = regexp.MustCompile(`^(\d+|\d{1,3}(?:[, \x{a0}\x{202f}]\d{3})+)(?:\.(\d+))?(?:[Ee]([+-]?\d+))?$`)

// agrees reports whether the displayed text is the stored number; a date or a boolean is not.
func agrees(value *big.Rat, shown string) bool {
	found := digits.FindAllString(shown, -1)
	if len(found) != 1 {
		return false
	}
	parts := grouped.FindStringSubmatch(found[0])
	if parts == nil {
		return false
	}
	plain := strings.NewReplacer(",", "", " ", "", "\u00a0", "", "\u202f", "").Replace(found[0])
	displayed, ok := new(big.Rat).SetString(plain)
	if !ok {
		return false
	}
	want := new(big.Rat).Abs(value)
	if strings.Contains(shown, "%") {
		want.Mul(want, big.NewRat(100, 1))
	}
	// Half of the last displayed digit is the largest rounding error.
	exponent, _ := strconv.Atoi(parts[3])
	step, ok := new(big.Rat).SetString("5e" + strconv.Itoa(exponent-len(parts[2])-1))
	return ok && displayed.Sub(displayed, want).Abs(displayed).Cmp(step) <= 0
}

func workbookCell(raw, shown string) cell {
	c := cell{text: strings.TrimSpace(shown)}
	// A value hidden by its format is still a value, not an empty cell.
	if c.text == "" {
		c.text = strings.TrimSpace(raw)
	}
	if !stored.MatchString(raw) {
		return c
	}
	parsed, err := strconv.ParseFloat(raw, 64)
	if err != nil {
		return c
	}
	// Excel keeps 15 significant digits; the rest is binary noise.
	value, ok := new(big.Rat).SetString(strconv.FormatFloat(parsed, 'g', 15, 64))
	if !ok {
		return c
	}
	// An accounting format shows zero as a dash, and a format may hide it.
	dash := value.Sign() == 0 && (shown == "" || strings.Contains(shown, "-") && !strings.ContainsFunc(shown, unicode.IsDigit))
	if raw == shown || dash || agrees(value, shown) {
		c.number = value
	}
	return c
}

func readWorkbook(ctx context.Context, data io.Reader, plan query) (Table, error) {
	broken := fmt.Errorf("%w: not a readable .xlsx workbook (protected, legacy or too large when unpacked)", ErrFormat)
	// Unpacked parts go to a directory of this call, which is removed even if opening fails.
	options := excelize.Options{UnzipSizeLimit: maxUnzip, UnzipXMLSizeLimit: maxInMemory}
	if directory, err := os.MkdirTemp("", "table-"); err == nil {
		defer func() { _ = os.RemoveAll(directory) }()
		options.TmpDir = directory
	}
	book, err := excelize.OpenReader(data, options)
	if err != nil {
		return Table{}, broken
	}
	defer func() { _ = book.Close() }()
	sheets := book.GetSheetList()
	sheet := plan.sheet
	if sheet == "" && len(sheets) > 0 {
		sheet = sheets[0]
	}
	if !slices.Contains(sheets, sheet) {
		return Table{}, badQuery("unknown sheet; sheets are %s", shorten(strings.Join(sheets, ", ")))
	}
	// Two iterators over one sheet: stored values and displayed values.
	raw, err := book.Rows(sheet)
	if err != nil {
		return Table{}, broken
	}
	defer func() { _ = raw.Close() }()
	shown, err := book.Rows(sheet)
	if err != nil {
		return Table{}, broken
	}
	defer func() { _ = shown.Close() }()
	s := &summary{plan: plan}
	var cells []cell
	for n := 0; raw.Next() && shown.Next(); n++ {
		if n%checkRows == 0 && ctx.Err() != nil {
			return Table{}, ctx.Err()
		}
		values, err := raw.Columns(excelize.Options{RawCellValue: true})
		if err != nil {
			return Table{}, broken
		}
		display, err := shown.Columns()
		if err != nil {
			return Table{}, broken
		}
		// Empty cells at the end of a row are dropped, separately in each form.
		cells = cells[:0]
		for i := range max(len(values), len(display)) {
			var value, text string
			if i < len(values) {
				value = values[i]
			}
			if i < len(display) {
				text = display[i]
			}
			cells = append(cells, workbookCell(value, text))
		}
		if err := s.add(cells, safeComma); err != nil {
			return Table{}, err
		}
	}
	if raw.Error() != nil || shown.Error() != nil {
		return Table{}, broken
	}
	table, err := s.table()
	table.Sheets, table.Sheet = sheets, sheet
	return table, err
}
