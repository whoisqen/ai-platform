package calc

import (
	"archive/zip"
	"bytes"
	"context"
	"errors"
	"fmt"
	"os"
	"strings"
	"testing"

	"github.com/xuri/excelize/v2"
)

// styled writes a header and one column of values with a number format.
func styled(t *testing.T, format string, values ...any) Column {
	t.Helper()
	f := excelize.NewFile()
	defer f.Close()
	style, err := f.NewStyle(&excelize.Style{CustomNumFmt: &format})
	if err != nil {
		t.Fatal(err)
	}
	if err := f.SetCellValue("Sheet1", "A1", "v"); err != nil {
		t.Fatal(err)
	}
	for i, value := range values {
		name := fmt.Sprintf("A%d", i+2)
		if err := f.SetCellValue("Sheet1", name, value); err != nil {
			t.Fatal(err)
		}
		if err := f.SetCellStyle("Sheet1", name, name, style); err != nil {
			t.Fatal(err)
		}
	}
	return column(t, readBook(t, f, "").Columns, "v")
}

func readBook(t *testing.T, f *excelize.File, query string) Table {
	t.Helper()
	buffer, err := f.WriteToBuffer()
	if err != nil {
		t.Fatal(err)
	}
	got, err := put(t, "u", "b.xlsx", buffer.Bytes()).Read(context.Background(), "u", "b.xlsx", query)
	if err != nil {
		t.Fatal(err)
	}
	return got
}

func TestFormattedNumbersAreSummed(t *testing.T) {
	cases := map[string]string{
		"General": "1235.75", "0": "1235.75", "#,##0": "1235.75", "#,##0.00": "1235.75", `"$"#,##0.00`: "1235.75",
		`#,##0.00 "UAH"`: "1235.75", "0.00E+00": "1235.75", "#,##0.00;(#,##0.00)": "1235.75", "0.00%": "1235.75",
	}
	for format, sum := range cases {
		got := styled(t, format, 1234.5, 1.25)
		if got.Numeric != 2 || got.Sum != sum {
			t.Errorf("%q: got %+v", format, got)
		}
	}
	if got := styled(t, "#,##0.00;(#,##0.00)", -1234.5); got.Sum != "-1234.5" {
		t.Errorf("negative in parentheses: %+v", got)
	}
	if got := styled(t, `_($* #,##0.00_);_($* (#,##0.00);_($* "-"??_);_(@_)`, 0, 5); got.Numeric != 2 || got.Sum != "5" {
		t.Errorf("accounting zero: %+v", got)
	}
}

func TestDatesAndBooleansAreNotSummed(t *testing.T) {
	for _, format := range []string{"mmm yyyy", "mmmm d, yyyy", "yyyy", "mm", "d", "yyyy-mm-dd", "d.mm", "h:mm", "[h]:mm", "mmm", "dddd"} {
		if got := styled(t, format, 45658.5); got.Numeric != 0 || got.Skipped != 1 {
			t.Errorf("%q: got %+v", format, got)
		}
	}
	if got := styled(t, "General", true, false); got.Numeric != 0 || got.Skipped != 2 {
		t.Errorf("booleans: %+v", got)
	}
}

func TestHiddenTrailingCell(t *testing.T) {
	for _, format := range []string{"#,##0;-#,##0;;", ";;;"} {
		if got := styled(t, format, 0, 0); got.Name != "v" {
			t.Errorf("%q: got %+v", format, got)
		}
	}
	f := excelize.NewFile()
	defer f.Close()
	hidden := ";;;"
	style, _ := f.NewStyle(&excelize.Style{CustomNumFmt: &hidden})
	_ = f.SetSheetRow("Sheet1", "A1", &[]any{"a", "b"})
	_ = f.SetSheetRow("Sheet1", "A2", &[]any{1, 7})
	_ = f.SetCellStyle("Sheet1", "B2", "B2", style)
	got := readBook(t, f, "")
	if column(t, got.Columns, "a").Sum != "1" || column(t, got.Columns, "b").Skipped != 1 {
		t.Errorf("got %+v", got.Columns)
	}
}

func TestLongIdentifierMatchesItself(t *testing.T) {
	f := excelize.NewFile()
	defer f.Close()
	_ = f.SetSheetRow("Sheet1", "A1", &[]any{"id"})
	_ = f.SetSheetRow("Sheet1", "A2", &[]any{"12345678901234567"})
	if got := readBook(t, f, "where=id=12345678901234567"); got.MatchedRows != 1 {
		t.Errorf("matched %d", got.MatchedRows)
	}
	if got := readBook(t, f, "where=id!=12345678901234567"); got.MatchedRows != 0 {
		t.Errorf("!= matched %d", got.MatchedRows)
	}
}

// Shared strings over the in-memory threshold are read from a temporary file.
func TestLargeSharedStrings(t *testing.T) {
	f := excelize.NewFile()
	defer f.Close()
	_ = f.SetSheetRow("Sheet1", "A1", &[]any{"key", "v"})
	for i := range 3000 {
		_ = f.SetSheetRow("Sheet1", fmt.Sprintf("A%d", i+2), &[]any{fmt.Sprintf("k%d %s %d", i%2, strings.Repeat("x", 500), i%2), 1})
	}
	got := readBook(t, f, "group=key")
	if len(got.Groups) != 2 || got.Groups[0].Rows != 1500 || !strings.HasPrefix(got.Groups[1].Key, "k1 xx") {
		t.Errorf("got %d rows, %d groups", got.Rows, len(got.Groups))
	}
}

func TestAmbiguousThousandsComma(t *testing.T) {
	got := read(t, "name\tprice\na\t1,234\nb\t0,125\nc\t2,5\n", "")
	expect(t, column(t, got.Columns, "price"), 2, 1, 0, "2.625", "0.125", "2.5", "1.3125")
	got = read(t, "name;price\na;1,234\n", "")
	expect(t, column(t, got.Columns, "price"), 1, 0, 0, "1.234", "1.234", "1.234", "1.234")
	_, err := put(t, "u", "f.csv", []byte("a\tb\n1\t2\n")).Read(context.Background(), "u", "f.csv", "where=a>1,234")
	if !errors.Is(err, ErrQuery) {
		t.Errorf("got %v, want ErrQuery", err)
	}
}

func TestNoTemporaryFilesAfterFailure(t *testing.T) {
	var buffer bytes.Buffer
	archive := zip.NewWriter(&buffer)
	sheet, err := archive.Create("xl/worksheets/sheet1.xml")
	if err != nil {
		t.Fatal(err)
	}
	if _, err := sheet.Write(bytes.Repeat([]byte("<a/>    "), 17<<17)); err != nil {
		t.Fatal(err)
	}
	damaged, err := archive.CreateRaw(&zip.FileHeader{Name: "xl/styles.xml", Method: zip.Deflate, CompressedSize64: 4, UncompressedSize64: 100})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := damaged.Write([]byte{0xff, 0xff, 0xff, 0xff}); err != nil {
		t.Fatal(err)
	}
	if err := archive.Close(); err != nil {
		t.Fatal(err)
	}
	tables := put(t, "u", "b.xlsx", buffer.Bytes())
	temporary := t.TempDir()
	t.Setenv("TMPDIR", temporary)
	if _, err := tables.Read(context.Background(), "u", "b.xlsx", ""); !errors.Is(err, ErrFormat) {
		t.Fatalf("got %v, want ErrFormat", err)
	}
	if left, err := os.ReadDir(temporary); err != nil || len(left) != 0 {
		t.Errorf("temporary files left: %v %v", left, err)
	}
}
