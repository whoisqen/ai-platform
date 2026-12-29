package calc

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/xuri/excelize/v2"
)

const sales = "region,product,amount,qty,date\nNorth,a,0.1,1,2025-01-02\nSouth,b,0.2,2,2025-01-03\nNorth,c,10,,2025-02-01\nSouth,d,n/a,4,\n"

// put writes a file into the owner's directory and returns the reader over the same root.
func put(t *testing.T, owner, name string, data []byte) *Tables {
	t.Helper()
	root := t.TempDir()
	write(t, root, owner, name, data)
	return NewTables(root)
}

func write(t *testing.T, root, owner, name string, data []byte) {
	t.Helper()
	dir := filepath.Join(root, OwnerDir(owner))
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, name), data, 0o600); err != nil {
		t.Fatal(err)
	}
}

func read(t *testing.T, csv, query string) Table {
	t.Helper()
	got, err := put(t, "u", "f.csv", []byte(csv)).Read(context.Background(), "u", "f.csv", query)
	if err != nil {
		t.Fatal(err)
	}
	return got
}

func column(t *testing.T, columns []Column, name string) Column {
	t.Helper()
	for _, c := range columns {
		if c.Name == name {
			return c
		}
	}
	t.Fatalf("no column %q in %+v", name, columns)
	return Column{}
}

func expect(t *testing.T, got Column, numeric, skipped, empty int, sum, low, high, average string) {
	t.Helper()
	want := Column{Name: got.Name, Numeric: numeric, Skipped: skipped, Empty: empty, Sum: sum, Min: low, Max: high, Average: average}
	if got != want {
		t.Errorf("got %+v, want %+v", got, want)
	}
}

func TestStructureAndTotals(t *testing.T) {
	got := read(t, "\ufeff"+sales, "")
	if got.Rows != 4 || got.MatchedRows != 4 || len(got.Columns) != 5 || got.Columns[0].Name != "region" {
		t.Fatalf("got %+v", got)
	}
	expect(t, column(t, got.Columns, "amount"), 3, 1, 0, "10.3", "0.1", "10", "3.433333333333")
	expect(t, column(t, got.Columns, "qty"), 3, 0, 1, "7", "1", "4", "2.333333333333")
	expect(t, column(t, got.Columns, "date"), 0, 3, 1, "", "", "", "")
}

func TestFilterGroupAndColumns(t *testing.T) {
	got := read(t, sales, "where=region=North; columns=amount")
	if got.MatchedRows != 2 || len(got.Columns) != 1 {
		t.Fatalf("got %+v", got)
	}
	expect(t, got.Columns[0], 2, 0, 0, "10.1", "0.1", "10", "5.05")

	got = read(t, sales, "group=region; columns=amount, qty; where=amount>=0.2")
	if got.MatchedRows != 2 || len(got.Groups) != 2 || got.Groups[0].Key != "North" || got.Groups[1].Key != "South" {
		t.Fatalf("got %+v", got)
	}
	if got.Groups[0].Rows != 1 || column(t, got.Groups[1].Columns, "qty").Sum != "2" {
		t.Errorf("got %+v", got.Groups)
	}
	for query, matched := range map[string]int{"where=qty!=1": 3, "where=qty>1": 2, "where=qty<=2": 2, "where=region=South; where=qty<3": 1, "where=date=": 1} {
		if got := read(t, sales, query); got.MatchedRows != matched {
			t.Errorf("%q: matched %d, want %d", query, got.MatchedRows, matched)
		}
	}
}

func TestSemicolonAndDecimalComma(t *testing.T) {
	got := read(t, "name;price\na;1 234,5\nb;0,5\nc;1\u00a0000.25\n", "")
	expect(t, column(t, got.Columns, "price"), 3, 0, 0, "2235.25", "0.5", "1234.5", "745.083333333333")
}

func TestAmbiguousCommaIsNotANumber(t *testing.T) {
	got := read(t, "name,price\na,\"1,234\"\nb,2\nc,1e999999999\n", "")
	expect(t, column(t, got.Columns, "price"), 1, 2, 0, "2", "2", "2", "2")
}

func TestHeaders(t *testing.T) {
	got := read(t, "\n\na,,a\n1,2,3\n\n4\n", "")
	if got.Rows != 2 || got.Columns[0].Name != "a" || got.Columns[1].Name != "column_2" || got.Columns[2].Name != "a_2" {
		t.Errorf("got %+v", got)
	}
}

func TestTableRejects(t *testing.T) {
	many := "k,v\n"
	for i := range 200 {
		many += fmt.Sprintf("g%d,1\n", i)
	}
	cases := []struct {
		name, data, query string
		want              error
	}{
		{"f.csv", sales, "where=nope=1", ErrQuery},
		{"f.csv", sales, "group=nope", ErrQuery},
		{"f.csv", sales, "columns=nope", ErrQuery},
		{"f.csv", sales, "select *", ErrQuery},
		{"f.csv", sales, "sheet=x", ErrQuery},
		{"f.csv", sales, "where=region>5x", ErrQuery},
		{"f.csv", many, "group=k", ErrQuery},
		{"f.csv", "a\n\xff\xfe\n", "", ErrFormat},
		{"f.csv", "a\n\"unclosed\n", "", ErrFormat},
		{"f.csv", "", "", ErrFormat},
		{"f.csv", strings.Repeat("a,", 300) + "a\n", "", ErrTooLarge},
		{"f.xls", "\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "", ErrFormat},
		{"f.xlsx", "not a workbook", "", ErrFormat},
		{"f.pdf", "x", "", ErrFormat},
	}
	for _, c := range cases {
		_, err := put(t, "u", c.name, []byte(c.data)).Read(context.Background(), "u", c.name, c.query)
		if !errors.Is(err, c.want) {
			t.Errorf("%s %.30q %q: got %v, want %v", c.name, c.data, c.query, err, c.want)
		}
	}
	_, err := put(t, "u", "f.csv", []byte(sales)).Read(context.Background(), "u", "f.csv", "group=nope")
	if err == nil || !strings.Contains(err.Error(), "region") {
		t.Errorf("an unknown column must list the available ones: %v", err)
	}
}

func TestOnlyOwnerReads(t *testing.T) {
	root := t.TempDir()
	write(t, root, "alice", "a.csv", []byte(sales))
	write(t, root, "bob", "b.csv", []byte(sales))
	bob := filepath.Join(root, OwnerDir("bob"))
	if err := os.Symlink("../"+OwnerDir("alice")+"/a.csv", filepath.Join(bob, "link.csv")); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(filepath.Join(bob, "dir.csv"), 0o700); err != nil {
		t.Fatal(err)
	}
	tables := NewTables(root)
	for _, name := range []string{
		"a.csv", "missing.csv", "../" + OwnerDir("alice") + "/a.csv", "link.csv", "dir.csv", "", ".", "..",
		filepath.Join(root, OwnerDir("alice"), "a.csv"), strings.Repeat("x", 300), "a\x00.csv",
	} {
		if _, err := tables.Read(context.Background(), "bob", name, ""); err != ErrNotFound {
			t.Errorf("%.40q: got %v, want exactly ErrNotFound", name, err)
		}
	}
	for _, subject := range []string{"carol", "", "../" + OwnerDir("alice")} {
		if _, err := tables.Read(context.Background(), subject, "a.csv", ""); err != ErrNotFound {
			t.Errorf("subject %q: got %v, want ErrNotFound", subject, err)
		}
	}
}

func TestSizeLimit(t *testing.T) {
	root := t.TempDir()
	write(t, root, "u", "big.csv", nil)
	if err := os.Truncate(filepath.Join(root, OwnerDir("u"), "big.csv"), MaxFileSize+1); err != nil {
		t.Fatal(err)
	}
	if _, err := NewTables(root).Read(context.Background(), "u", "big.csv", ""); !errors.Is(err, ErrTooLarge) {
		t.Errorf("got %v, want ErrTooLarge", err)
	}
}

func TestCancelled(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	_, err := put(t, "u", "f.csv", []byte(sales)).Read(ctx, "u", "f.csv", "")
	if !errors.Is(err, context.Canceled) {
		t.Errorf("got %v, want context.Canceled", err)
	}
}

func workbook(t *testing.T) []byte {
	t.Helper()
	f := excelize.NewFile()
	defer f.Close()
	rows := [][]any{
		{"region", "amount", "when", "share"},
		{"North", 0.1, time.Date(2025, 1, 2, 0, 0, 0, 0, time.UTC), 0.15},
		{"South", 0.2, time.Date(2025, 1, 3, 0, 0, 0, 0, time.UTC), 0.25},
	}
	for i, row := range rows {
		if err := f.SetSheetRow("Sheet1", fmt.Sprintf("A%d", i+1), &row); err != nil {
			t.Fatal(err)
		}
	}
	percent, err := f.NewStyle(&excelize.Style{NumFmt: 9})
	if err != nil {
		t.Fatal(err)
	}
	if err := f.SetCellStyle("Sheet1", "D2", "D3", percent); err != nil {
		t.Fatal(err)
	}
	if _, err := f.NewSheet("Other"); err != nil {
		t.Fatal(err)
	}
	if err := f.SetSheetRow("Other", "A1", &[]any{"x"}); err != nil {
		t.Fatal(err)
	}
	if err := f.SetSheetRow("Other", "A2", &[]any{5}); err != nil {
		t.Fatal(err)
	}
	buffer, err := f.WriteToBuffer()
	if err != nil {
		t.Fatal(err)
	}
	return buffer.Bytes()
}

func TestWorkbook(t *testing.T) {
	tables := put(t, "u", "Book.XLSX", workbook(t))
	got, err := tables.Read(context.Background(), "u", "Book.XLSX", "")
	if err != nil {
		t.Fatal(err)
	}
	if got.Sheet != "Sheet1" || len(got.Sheets) != 2 || got.Rows != 2 {
		t.Fatalf("got %+v", got)
	}
	expect(t, column(t, got.Columns, "amount"), 2, 0, 0, "0.3", "0.1", "0.2", "0.15")
	expect(t, column(t, got.Columns, "when"), 0, 2, 0, "", "", "", "")
	expect(t, column(t, got.Columns, "share"), 2, 0, 0, "0.4", "0.15", "0.25", "0.2")

	got, err = tables.Read(context.Background(), "u", "Book.XLSX", "sheet=Other")
	if err != nil || column(t, got.Columns, "x").Sum != "5" {
		t.Fatalf("got %+v, %v", got, err)
	}
	if _, err := tables.Read(context.Background(), "u", "Book.XLSX", "sheet=None"); !errors.Is(err, ErrQuery) {
		t.Errorf("got %v, want ErrQuery", err)
	}
}
