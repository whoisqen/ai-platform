package calc

import (
	"bufio"
	"context"
	"encoding/csv"
	"errors"
	"fmt"
	"io"
	"math/big"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"unicode/utf8"

	"github.com/xuri/excelize/v2"
)

const (
	sniffSize = 64 << 10
	maxUnzip  = 1 << 30
	checkRows = 1000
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
	// With a comma delimiter, "1,234" may mean a thousand or a fraction, so it is not a number.
	decimalComma := reader.Comma != ','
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
			cells = append(cells, cell{value, parseNumber(value, decimalComma)})
		}
		if err := s.add(cells, decimalComma); err != nil {
			return Table{}, err
		}
	}
}

// A workbook stores dates as numbers, so the displayed form tells them apart.
var dateLike = regexp.MustCompile(`\d[/.]\d{1,2}[/.]\d|\d-\d|\d-[A-Za-z]{3}|[A-Za-z]{3}-\d|\d:\d\d`)

var stored = regexp.MustCompile(`^-?\d+(\.\d+)?([Ee][+-]?\d+)?$`)

func workbookCell(raw, shown string) cell {
	c := cell{text: strings.TrimSpace(shown)}
	if !stored.MatchString(raw) || raw != shown && dateLike.MatchString(shown) {
		return c
	}
	value, err := strconv.ParseFloat(raw, 64)
	if err != nil {
		return c
	}
	// Excel keeps 15 significant digits; the rest is binary noise.
	c.number, _ = new(big.Rat).SetString(strconv.FormatFloat(value, 'g', 15, 64))
	return c
}

func readWorkbook(ctx context.Context, data io.Reader, plan query) (Table, error) {
	broken := fmt.Errorf("%w: not a readable .xlsx workbook (protected, legacy or too large when unpacked)", ErrFormat)
	book, err := excelize.OpenReader(data, excelize.Options{UnzipSizeLimit: maxUnzip})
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
		if err != nil || len(display) != len(values) {
			return Table{}, broken
		}
		cells = cells[:0]
		for i, value := range values {
			cells = append(cells, workbookCell(value, display[i]))
		}
		if err := s.add(cells, true); err != nil {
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
