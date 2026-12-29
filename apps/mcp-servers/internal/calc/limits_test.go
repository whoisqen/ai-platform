package calc

import (
	"archive/zip"
	"bytes"
	"context"
	"errors"
	"fmt"
	"net/http"
	"runtime"
	"strings"
	"testing"
	"time"

	"github.com/xuri/excelize/v2"
)

// rezip copies a workbook, replacing or adding the given parts.
func rezip(t *testing.T, workbook []byte, parts map[string]string) []byte {
	t.Helper()
	source, err := zip.NewReader(bytes.NewReader(workbook), int64(len(workbook)))
	if err != nil {
		t.Fatal(err)
	}
	var out bytes.Buffer
	archive := zip.NewWriter(&out)
	for _, part := range source.File {
		if _, replaced := parts[part.Name]; !replaced {
			if err := archive.Copy(part); err != nil {
				t.Fatal(err)
			}
		}
	}
	for name, content := range parts {
		w, err := archive.Create(name)
		if err != nil {
			t.Fatal(err)
		}
		if _, err := w.Write([]byte(content)); err != nil {
			t.Fatal(err)
		}
	}
	if err := archive.Close(); err != nil {
		t.Fatal(err)
	}
	return out.Bytes()
}

func sheetOf(rows string) map[string]string {
	return map[string]string{"xl/worksheets/sheet1.xml": `<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>` + rows + `</sheetData></worksheet>`}
}

func readBytes(t *testing.T, name string, data []byte, query string) (Table, error) {
	t.Helper()
	return put(t, "u", name, data).Read(context.Background(), "u", name, query)
}

func TestBloatedParts(t *testing.T) {
	base := workbook(t)
	styles := `<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><cellXfs>` + strings.Repeat("<xf/>", 1<<20) + `</cellXfs></styleSheet>`
	many := map[string]string{}
	for i := range 12 {
		many[fmt.Sprintf("xl/extra%d.xml", i)] = strings.Repeat(" ", 3<<20)
	}
	shared := `<sst>` + strings.Repeat("<si/>", 9<<20) + `</sst>`
	cases := map[string]map[string]string{
		"styles":         {"xl/styles.xml": styles},
		"theme":          {"xl/theme/theme1.xml": strings.Repeat(" ", 5<<20)},
		"workbook":       {"xl/workbook.xml": strings.Repeat(" ", 5<<20)},
		"total":          many,
		"shared strings": {"xl/sharedStrings.xml": shared},
		"long text":      sheetOf(`<row><c t="str"><v>` + strings.Repeat("x", 2<<20) + `</v></c></row>`),
		"comment":        sheetOf(`<!-- x -->`),
		"depth":          sheetOf(strings.Repeat("<a>", 1000) + strings.Repeat("</a>", 1000)),
	}
	for name, parts := range cases {
		if _, err := readBytes(t, "b.xlsx", rezip(t, base, parts), ""); !errors.Is(err, ErrTooLarge) && !errors.Is(err, ErrFormat) {
			t.Errorf("%s: got %v, want a rejection", name, err)
		}
	}
}

func TestWorkbookNeedsTemporaryDirectory(t *testing.T) {
	tables := put(t, "u", "b.xlsx", workbook(t))
	t.Setenv("TMPDIR", "/nonexistent")
	if _, err := tables.Read(context.Background(), "u", "b.xlsx", ""); !errors.Is(err, ErrUnavailable) {
		t.Errorf("got %v, want ErrUnavailable", err)
	}
}

func TestLongCSVRecords(t *testing.T) {
	commas := strings.Repeat(",", 10<<20)
	cases := map[string]string{
		"header commas": commas + "\n1\n",
		"data commas":   "a,b\n" + commas + "\n",
		"wide row":      "a,b\n" + strings.Repeat("1,", maxColumns) + "1\n",
		"long line":     "a\n" + strings.Repeat("x", 2<<20) + "\n",
		"long quoted":   "a\n\"" + strings.Repeat("x\n", 1<<20) + "\"\n",
	}
	for name, data := range cases {
		tables := put(t, "u", "f.csv", []byte(data))
		var before, after runtime.MemStats
		runtime.ReadMemStats(&before)
		_, err := tables.Read(context.Background(), "u", "f.csv", "")
		runtime.ReadMemStats(&after)
		if !errors.Is(err, ErrTooLarge) {
			t.Errorf("%s: got %v, want ErrTooLarge", name, err)
		}
		if used := after.TotalAlloc - before.TotalAlloc; used > 20<<20 {
			t.Errorf("%s: allocated %d MB", name, used>>20)
		}
	}
	// Delimiters and line breaks inside quotes are one field.
	got := read(t, "a,b\n\""+strings.Repeat(",\n", 1000)+"\"\"\",1\n", "")
	if got.Rows != 1 || column(t, got.Columns, "b").Sum != "1" {
		t.Errorf("got %+v", got)
	}
}

func TestCellsBeyondColumnLimit(t *testing.T) {
	base := workbook(t)
	for name, rows := range map[string]string{
		"far reference": `<row r="1"><c r="A1"><v>1</v></c></row><row r="2"><c r="XFD2"><v>1</v></c></row>`,
		"no reference":  `<row>` + strings.Repeat(`<c><v>1</v></c>`, maxColumns+1) + `</row>`,
		"formulas":      `<row>` + strings.Repeat(`<c t="str"><f>""</f><v/></c>`, maxColumns+1) + `</row>`,
	} {
		if _, err := readBytes(t, "b.xlsx", rezip(t, base, sheetOf(rows)), ""); !errors.Is(err, ErrTooLarge) {
			t.Errorf("%s: got %v, want ErrTooLarge", name, err)
		}
	}
	// Formatting without a value is harmless, however far it reaches.
	rows := `<row r="1"><c r="A1"><v>1</v></c><c r="XFD1" s="0"/></row><row r="2"><c r="A2"><v>2</v></c><c r="XFD2" s="0"/></row>`
	if got, err := readBytes(t, "b.xlsx", rezip(t, base, sheetOf(rows)), ""); err != nil || got.Rows != 1 {
		t.Errorf("got %+v, %v", got, err)
	}
}

func TestDeadline(t *testing.T) {
	for name, data := range map[string][]byte{"f.csv": []byte(sales), "b.xlsx": workbook(t)} {
		tables := put(t, "u", name, data)
		tables.timeout = time.Nanosecond
		if _, err := tables.Read(context.Background(), "u", name, ""); !errors.Is(err, ErrTimeout) {
			t.Errorf("%s: got %v, want ErrTimeout", name, err)
		}
		// Waiting for the slot is inside the deadline too.
		tables.timeout = 10 * time.Millisecond
		tables.slots <- struct{}{}
		if _, err := tables.Read(context.Background(), "u", name, ""); !errors.Is(err, ErrTimeout) {
			t.Errorf("%s while busy: got %v, want ErrTimeout", name, err)
		}
	}
}

// A client that goes away must not keep the only reading slot.
func TestDisconnectFreesSlot(t *testing.T) {
	for _, version := range []string{"2025-06-18", "2025-11-25"} {
		t.Run(version, func(t *testing.T) {
			data := "a,b,c,d\n" + strings.Repeat("1.5,2.5,3.5,4.5\n", 2_000_000)
			tables := put(t, "u", "f.csv", []byte(data))
			web, token := serve(t, tables)
			ctx, cancel := context.WithCancel(context.Background())
			defer cancel()
			request, err := http.NewRequestWithContext(ctx, http.MethodPost, web.URL, strings.NewReader(
				`{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"read_table","arguments":{"file":"f.csv"}}}`))
			if err != nil {
				t.Fatal(err)
			}
			request.Header.Set("Authorization", "Bearer "+token("u"))
			request.Header.Set("Content-Type", "application/json")
			request.Header.Set("Accept", "application/json, text/event-stream")
			request.Header.Set("Mcp-Protocol-Version", version)
			done := make(chan struct{})
			go func() {
				defer close(done)
				if response, err := http.DefaultClient.Do(request); err == nil {
					_, _ = bytes.NewBuffer(nil).ReadFrom(response.Body)
					_ = response.Body.Close()
				}
			}()
			waitSlots(t, tables, 1, 10*time.Second)
			cancel()
			waitSlots(t, tables, 0, time.Second)
			<-done
		})
	}
}

func waitSlots(t *testing.T, tables *Tables, want int, limit time.Duration) {
	t.Helper()
	for end := time.Now().Add(limit); len(tables.slots) != want; time.Sleep(5 * time.Millisecond) {
		if time.Now().After(end) {
			t.Fatalf("%d slots taken after %v, want %d", len(tables.slots), limit, want)
		}
	}
}

func TestUnreadableConditionIsVisible(t *testing.T) {
	csv := "a,price\nx,5\ny,n/a\nz,$200\nw,\n"
	for query, unreadable := range map[string]int{"where=price>1": 2, "where=price=5": 2, "where=price!=5": 2, "where=a=x": 0} {
		if got := read(t, csv, query); got.UnreadableRows != unreadable {
			t.Errorf("%q: got %+v", query, got)
		}
	}
}

func TestUncachedFormulaFails(t *testing.T) {
	f := excelize.NewFile()
	defer f.Close()
	_ = f.SetSheetRow("Sheet1", "A1", &[]any{"v"})
	_ = f.SetSheetRow("Sheet1", "A2", &[]any{1})
	if err := f.SetCellFormula("Sheet1", "A3", "A2*2"); err != nil {
		t.Fatal(err)
	}
	buffer, err := f.WriteToBuffer()
	if err != nil {
		t.Fatal(err)
	}
	_, err = readBytes(t, "b.xlsx", buffer.Bytes(), "")
	if !errors.Is(err, ErrFormat) || !strings.Contains(err.Error(), "formula") {
		t.Errorf("got %v", err)
	}
	cached := `<row><c t="str"><v>v</v></c></row><row><c><f>1+1</f><v>2</v></c></row><row><c t="str"><f>""</f><v></v></c></row>`
	if got, err := readBytes(t, "b.xlsx", rezip(t, workbook(t), sheetOf(cached)), ""); err != nil || column(t, got.Columns, "v").Sum != "2" {
		t.Errorf("cached: %+v, %v", got, err)
	}
}

func TestSingleColumnDecimalComma(t *testing.T) {
	got := read(t, "price\n2,5\n0,5\n1,234\n", "")
	if len(got.Columns) != 1 || got.IgnoredCells != 0 {
		t.Fatalf("got %+v", got)
	}
	expect(t, got.Columns[0], 2, 1, 0, "3", "0.5", "2.5", "1.5")
}

func TestDotThousandsInSemicolonFile(t *testing.T) {
	got := read(t, "n;price\na;1.234\nb;1.5\nc;0.125\nd;1.234,5\n", "")
	expect(t, column(t, got.Columns, "price"), 2, 2, 0, "1.625", "0.125", "1.5", "0.8125")
	// With a comma delimiter a dot is the decimal point.
	got = read(t, "n,price\na,1.234\n", "where=price>1.233")
	if got.MatchedRows != 1 {
		t.Errorf("got %+v", got)
	}
}

func TestDuplicateHeaders(t *testing.T) {
	got := read(t, "a,a_2,a,a\n1,2,3,4\n", "")
	var names []string
	for _, c := range got.Columns {
		names = append(names, c.Name)
	}
	if want := "a a_2 a_3 a_4"; strings.Join(names, " ") != want {
		t.Errorf("got %v, want %s", names, want)
	}
}

func TestSheetListIsCapped(t *testing.T) {
	f := excelize.NewFile()
	defer f.Close()
	_ = f.SetSheetRow("Sheet1", "A1", &[]any{"v"})
	for i := range 80 {
		if _, err := f.NewSheet(fmt.Sprintf("S%d", i)); err != nil {
			t.Fatal(err)
		}
	}
	got := readBook(t, f, "")
	if len(got.Sheets) != maxSheets || got.SheetCount != 81 {
		t.Errorf("got %d names, count %d", len(got.Sheets), got.SheetCount)
	}
}

// The library appends every cell of a row, so repeated or nested ones would grow without bound.
func TestMalformedRowsAndLongStrings(t *testing.T) {
	base := workbook(t)
	runs := strings.Repeat("<r><t>"+strings.Repeat("x", 100<<10)+"</t></r>", 20)
	cases := map[string]map[string]string{
		"repeated column":  sheetOf(`<row r="1"><c r="A1"><v>1</v></c><c r="A1"><v>1</v></c></row>`),
		"repeated row":     sheetOf(`<row r="1"><c r="A1"><v>1</v></c></row><row r="1"><c r="B1"><v>1</v></c></row>`),
		"nested row":       sheetOf(`<row r="1"><c r="A1"><row r="2"/></c></row>`),
		"long rich string": {"xl/sharedStrings.xml": `<sst><si>` + runs + `</si></sst>`},
		"long inline":      sheetOf(`<row><c t="inlineStr"><is>` + runs + `</is></c></row>`),
	}
	for name, parts := range cases {
		if _, err := readBytes(t, "b.xlsx", rezip(t, base, parts), ""); !errors.Is(err, ErrTooLarge) && !errors.Is(err, ErrFormat) {
			t.Errorf("%s: got %v, want a rejection", name, err)
		}
	}
}

// openpyxl stores a formula it has not computed with an empty value.
func TestEmptySavedValueIsUncached(t *testing.T) {
	for _, empty := range []string{`<v></v>`, `<v/>`, `<v> </v>`} {
		rows := `<row><c t="str"><v>v</v></c></row><row><c><v>1</v></c></row><row><c><f>1+1</f>` + empty + `</c></row>`
		_, err := readBytes(t, "b.xlsx", rezip(t, workbook(t), sheetOf(rows)), "")
		if !errors.Is(err, ErrFormat) || !strings.Contains(err.Error(), "formula") {
			t.Errorf("%q: got %v", empty, err)
		}
	}
}

// moved rewrites the workbook so that the first sheet lives outside xl/worksheets.
func moved(t *testing.T, root, rows string) []byte {
	t.Helper()
	base := workbook(t)
	archive, err := zip.NewReader(bytes.NewReader(base), int64(len(base)))
	if err != nil {
		t.Fatal(err)
	}
	file, err := archive.Open("xl/_rels/workbook.xml.rels")
	if err != nil {
		t.Fatal(err)
	}
	var rels bytes.Buffer
	if _, err := rels.ReadFrom(file); err != nil {
		t.Fatal(err)
	}
	changed := strings.Replace(rels.String(), "worksheets/sheet1.xml", "other.xml", 1)
	if changed == rels.String() {
		t.Fatal("no relationship to replace")
	}
	sheet := `<` + root + ` xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>` + rows + `</sheetData></` + root + `>`
	return rezip(t, base, map[string]string{"xl/_rels/workbook.xml.rels": changed, "xl/other.xml": sheet})
}

func TestSheetOutsideWorksheets(t *testing.T) {
	plain := `<row r="1"><c r="A1"><v>1</v></c></row><row r="2"><c r="A2"><v>5</v></c></row>`
	if got, err := readBytes(t, "b.xlsx", moved(t, "worksheet", plain), ""); err != nil || got.Rows != 1 {
		t.Fatalf("the moved sheet is not read: %+v, %v", got, err)
	}
	wide := `<row r="1"><c r="A1"><v>1</v></c></row><row r="2"><c r="XFD2"><v>1</v></c></row>`
	// The second root name hides the sheet from the check by content.
	for _, root := range []string{"worksheet", "other"} {
		if _, err := readBytes(t, "b.xlsx", moved(t, root, wide), ""); !errors.Is(err, ErrTooLarge) {
			t.Errorf("%s: got %v, want ErrTooLarge", root, err)
		}
	}
	uncached := `<row r="1"><c r="A1"><v>1</v></c></row><row r="2"><c r="A2"><f>A1</f></c></row>`
	if _, err := readBytes(t, "b.xlsx", moved(t, "worksheet", uncached), ""); !errors.Is(err, ErrFormat) {
		t.Errorf("uncached: got %v, want ErrFormat", err)
	}
}
