package calc

import (
	"archive/zip"
	"bytes"
	"context"
	"encoding/xml"
	"errors"
	"fmt"
	"io"
	"strconv"
	"strings"
)

// The workbook library builds whole parts and rows in memory, so they are bounded before it runs.
const (
	maxParts      = 2000
	maxPart       = 4 << 20
	maxOtherParts = 32 << 20
	// A cell of 32767 characters stays well under this.
	maxRun      = 1 << 20
	maxElements = 6 << 20
	maxNesting  = 100
	// maxText bounds one string; Excel allows 32767 characters in a cell.
	maxText       = 256 << 10
	checkedTokens = 4096
)

var errWorkbookBounds = fmt.Errorf("%w: a part of the workbook is too large", ErrTooLarge)

// inspect rejects a workbook that would cost too much to read or whose totals would be incomplete.
func inspect(ctx context.Context, data []byte) error {
	archive, err := zip.NewReader(bytes.NewReader(data), int64(len(data)))
	if err != nil {
		return fmt.Errorf("%w: not an .xlsx workbook (protected or legacy)", ErrFormat)
	}
	if len(archive.File) > maxParts {
		return errWorkbookBounds
	}
	var unpacked, others uint64
	for _, part := range archive.File {
		// The library matches names like this.
		name := strings.ToLower(strings.ReplaceAll(part.Name, "\\", "/"))
		large := strings.HasPrefix(name, "xl/worksheets/sheet")
		shared := name == "xl/sharedstrings.xml"
		// The zip reader fails on a part that is longer than it declares.
		size := part.UncompressedSize64
		if size > maxUnzip || unpacked+size > maxUnzip {
			return errWorkbookBounds
		}
		unpacked += size
		if !large && !shared {
			others += size
			if size > maxPart || others > maxOtherParts {
				return errWorkbookBounds
			}
		}
		// A relationship may point anywhere, so a sheet is also known by its root element.
		sheet := strings.HasSuffix(name, ".xml") && (strings.HasPrefix(name, "xl/worksheets/") || !shared && rootName(part) == "worksheet")
		if !large && !shared && !sheet {
			continue
		}
		if err := scan(ctx, part, sheet); err != nil {
			return err
		}
	}
	return nil
}

// rootName is the local name of the first element, or empty if the part is not readable XML.
func rootName(part *zip.File) string {
	source, err := part.Open()
	if err != nil {
		return ""
	}
	defer source.Close()
	decoder := xml.NewDecoder(source)
	for {
		token, err := decoder.RawToken()
		if err != nil {
			return ""
		}
		if element, ok := token.(xml.StartElement); ok {
			return element.Name.Local
		}
	}
}

// boundedXML refuses long stretches without a tag, comments and, if limited, too many tags.
type boundedXML struct {
	source    io.Reader
	run, tags int
	last      byte
	limited   bool
}

func (b *boundedXML) Read(p []byte) (int, error) {
	n, err := b.source.Read(p)
	for _, c := range p[:n] {
		b.run++
		if c == '<' {
			b.run = 0
			b.tags++
		}
		if b.run > maxRun || b.limited && b.tags > maxElements || c == '!' && b.last == '<' {
			return 0, errWorkbookBounds
		}
		b.last = c
	}
	return n, err
}

// columnNumber reads the column number of a cell reference.
func columnNumber(reference string) int {
	n := 0
	for _, r := range strings.ToUpper(reference) {
		if r == '$' {
			continue
		}
		if r < 'A' || r > 'Z' {
			break
		}
		if n = n*26 + int(r-'A') + 1; n > maxParts*maxParts {
			break
		}
	}
	return n
}

// scan walks the XML of shared strings or of a worksheet.
func scan(ctx context.Context, part *zip.File, sheet bool) error {
	source, err := part.Open()
	if err != nil {
		return fmt.Errorf("%w: the file is damaged", ErrFormat)
	}
	defer source.Close()
	decoder := xml.NewDecoder(&boundedXML{source: source, limited: !sheet})
	var structure sheetRows
	depth, text := 0, 0
	for n := 0; ; n++ {
		if n%checkedTokens == 0 && ctx.Err() != nil {
			return ctx.Err()
		}
		token, err := decoder.RawToken()
		switch {
		case errors.Is(err, io.EOF):
			return nil
		case errors.Is(err, ErrTooLarge):
			return errWorkbookBounds
		case err != nil:
			return fmt.Errorf("%w: the file is damaged", ErrFormat)
		}
		switch element := token.(type) {
		case xml.StartElement:
			if depth++; depth > maxNesting {
				return errWorkbookBounds
			}
			// A string is a shared item or a cell, however many runs it has.
			if name := element.Name.Local; name == "si" || name == "c" {
				text = 0
			}
			if sheet {
				if err := structure.start(element); err != nil {
					return err
				}
			}
		case xml.CharData:
			structure.content(element)
			if text += len(element); text > maxText && depth > 1 {
				return errWorkbookBounds
			}
		case xml.EndElement:
			depth--
			if element.Name.Local == "v" {
				structure.inValue = false
			}
			if sheet && element.Name.Local == "c" {
				if err := structure.endCell(); err != nil {
					return err
				}
			}
		}
	}
}

// sheetRows follows rows and cells the way the library does, and accepts only what a spreadsheet writes.
type sheetRows struct {
	row, column            int
	inCell, formula, value bool
	inValue, text          bool
}

// content notes a saved value; an empty <v> is how an uncomputed formula is often written.
func (s *sheetRows) content(text xml.CharData) {
	if s.inValue && len(bytes.TrimSpace(text)) > 0 {
		s.value = true
	}
}

var errRowOrder = fmt.Errorf("%w: rows or cells are out of order", ErrFormat)

func attribute(element xml.StartElement, name string) string {
	found := ""
	for _, a := range element.Attr {
		if a.Name.Local == name {
			found = a.Value
		}
	}
	return found
}

func (s *sheetRows) start(element xml.StartElement) error {
	switch element.Name.Local {
	case "row":
		number := s.row + 1
		if reference := attribute(element, "r"); reference != "" {
			number, _ = strconv.Atoi(reference)
		}
		if s.inCell || number <= s.row {
			return errRowOrder
		}
		s.row, s.column = number, 0
	case "c":
		number := s.column + 1
		if reference := attribute(element, "r"); reference != "" {
			number = columnNumber(reference)
		}
		if s.inCell || number <= s.column {
			return errRowOrder
		}
		s.column, s.inCell, s.formula = number, true, false
		// A text formula may well result in an empty string.
		s.value, s.text = false, attribute(element, "t") == "str"
	case "f":
		s.formula = true
	case "v":
		s.inValue = true
		if s.text {
			s.value = true
		}
	case "is":
		s.value = true
	}
	return nil
}

func (s *sheetRows) endCell() error {
	s.inCell = false
	// Cells with formatting only are not read, however far right they are.
	if (s.formula || s.value) && s.column > maxColumns {
		return fmt.Errorf("%w: a row has a value beyond column %d", ErrTooLarge, maxColumns)
	}
	if s.formula && !s.value {
		return fmt.Errorf("%w: a formula has no saved value; open and save the file in a spreadsheet application", ErrFormat)
	}
	return nil
}
