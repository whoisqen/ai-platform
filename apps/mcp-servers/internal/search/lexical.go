// Copy of apps/indexer/internal/lexical; its testdata/terms.json keeps both identical.
package search

import (
	"hash/fnv"
	"slices"
	"strings"
	"unicode"
)

// Words are cut to this many characters, which matches most inflected forms without a stemmer.
const prefix = 6

// sparse is a Qdrant sparse vector; the collection applies IDF.
type sparse struct {
	Indices []uint32  `json:"indices"`
	Values  []float32 `json:"values"`
}

var apostrophes = strings.NewReplacer("'", "", "’", "", "ʼ", "")

// terms returns the normalized words of a text; single letters carry no meaning.
func terms(text string) []string {
	words := strings.FieldsFunc(apostrophes.Replace(strings.ToLower(text)), func(r rune) bool {
		return !unicode.IsLetter(r) && !unicode.IsDigit(r)
	})
	found := []string{}
	for _, word := range words {
		runes := []rune(word)
		if len(runes) == 1 && !unicode.IsDigit(runes[0]) {
			continue
		}
		found = append(found, string(runes[:min(len(runes), prefix)]))
	}
	return found
}

// vector weighs each term by its saturated frequency.
func vector(text string) sparse {
	counts := map[uint32]float32{}
	for _, term := range terms(text) {
		hash := fnv.New32a()
		_, _ = hash.Write([]byte(term))
		counts[hash.Sum32()]++
	}
	out := sparse{Indices: []uint32{}, Values: []float32{}}
	for index := range counts {
		out.Indices = append(out.Indices, index)
	}
	slices.Sort(out.Indices)
	for _, index := range out.Indices {
		out.Values = append(out.Values, counts[index]/(counts[index]+1.2))
	}
	return out
}
