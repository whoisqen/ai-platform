// Package lexical turns text into sparse term vectors for keyword search.
// apps/mcp-servers/internal/search has a copy; testdata/terms.json keeps both identical.
package lexical

import (
	"hash/fnv"
	"slices"
	"strings"
	"unicode"
)

// Version changes when terms or vector names change, so that documents are indexed again.
const Version = 1

// Words are cut to this many characters, which matches most inflected forms without a stemmer.
const prefix = 6

// Sparse is a Qdrant sparse vector; the collection applies IDF.
type Sparse struct {
	Indices []uint32  `json:"indices"`
	Values  []float32 `json:"values"`
}

var apostrophes = strings.NewReplacer("'", "", "’", "", "ʼ", "")

// Terms returns the normalized words of a text; single letters carry no meaning.
func Terms(text string) []string {
	words := strings.FieldsFunc(apostrophes.Replace(strings.ToLower(text)), func(r rune) bool {
		return !unicode.IsLetter(r) && !unicode.IsDigit(r)
	})
	terms := []string{}
	for _, word := range words {
		runes := []rune(word)
		if len(runes) == 1 && !unicode.IsDigit(runes[0]) {
			continue
		}
		terms = append(terms, string(runes[:min(len(runes), prefix)]))
	}
	return terms
}

// Vector weighs each term by its saturated frequency.
func Vector(text string) Sparse {
	counts := map[uint32]float32{}
	for _, term := range Terms(text) {
		hash := fnv.New32a()
		_, _ = hash.Write([]byte(term))
		counts[hash.Sum32()]++
	}
	sparse := Sparse{Indices: []uint32{}, Values: []float32{}}
	for index := range counts {
		sparse.Indices = append(sparse.Indices, index)
	}
	slices.Sort(sparse.Indices)
	for _, index := range sparse.Indices {
		sparse.Values = append(sparse.Values, counts[index]/(counts[index]+1.2))
	}
	return sparse
}
