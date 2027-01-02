package proxy

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"strings"
	"sync"
)

var (
	errTooLarge = errors.New("the request body is too large")
	errBusy     = errors.New("too many request bodies are buffered")
)

// budget bounds the memory of all buffered bodies together.
type budget struct {
	mu   sync.Mutex
	free int64
}

func (b *budget) take(n int64) bool {
	b.mu.Lock()
	defer b.mu.Unlock()
	if n > b.free {
		return false
	}
	b.free -= n
	return true
}

func (b *budget) give(n int64) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.free += n
}

// body is a buffered request body; Close returns its bytes to the budget.
type body struct {
	mu     sync.Mutex
	reader *bytes.Reader
	held   int64
	budget *budget
}

func (b *body) Read(p []byte) (int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.reader == nil {
		return 0, errors.New("the body is closed")
	}
	return b.reader.Read(p)
}

func (b *body) Close() error {
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.reader != nil {
		b.reader = nil
		b.budget.give(b.held)
	}
	return nil
}

// buffer reads the body, reserving memory as it arrives so that a declared length reserves nothing.
func buffer(source io.Reader, length, most int64, all *budget) (data []byte, held int64, err error) {
	if length > most {
		return nil, 0, errTooLarge
	}
	if length >= 0 {
		most = length
	}
	defer func() {
		if err != nil {
			all.give(held)
			data, held = nil, 0
		}
	}()
	grow := func(size int64) error {
		if !all.take(size) {
			return errBusy
		}
		next := make([]byte, len(data), size)
		copy(next, data)
		all.give(held)
		data, held = next, size
		return nil
	}
	if err := grow(min(most, 32<<10)); err != nil {
		return data, held, err
	}
	for {
		if len(data) == cap(data) {
			if held == most {
				var extra [1]byte
				n, err := io.ReadFull(source, extra[:])
				switch {
				case n > 0:
					return data, held, errTooLarge
				case err == io.EOF:
					return data, held, nil
				}
				return data, held, err
			}
			if err := grow(min(most, 2*held)); err != nil {
				return data, held, err
			}
		}
		n, err := source.Read(data[len(data):cap(data)])
		data = data[:len(data)+n]
		if err == io.EOF {
			return data, held, nil
		}
		if err != nil {
			return data, held, err
		}
	}
}

// model returns the single top-level "model" string; it does not copy the body.
func model(data []byte) (string, error) {
	if !json.Valid(data) {
		return "", errors.New("the body is not valid JSON")
	}
	i := space(data, 0)
	if data[i] != '{' {
		return "", errors.New("the body is not a JSON object")
	}
	name, found := "", false
	for i = space(data, i+1); data[i] != '}'; {
		end := stringEnd(data, i)
		var key string
		// An escaped "model" is at most 32 bytes long, so longer keys are not decoded.
		if end-i <= 32 {
			if err := json.Unmarshal(data[i:end], &key); err != nil {
				return "", errors.New("unreadable key")
			}
		}
		start := space(data, space(data, end)+1)
		end = valueEnd(data, start)
		// Other spellings are refused too: a server may match the name without regard to case.
		if strings.EqualFold(key, "model") {
			if found || key != "model" {
				return "", errors.New("the body must have exactly one \"model\" key")
			}
			found = true
			if data[start] != '"' || end-start > 1024 || json.Unmarshal(data[start:end], &name) != nil {
				return "", errors.New("\"model\" must be a short string")
			}
		}
		if i = space(data, end); data[i] == ',' {
			i = space(data, i+1)
		}
	}
	if !found {
		return "", errors.New("the body has no \"model\"")
	}
	return name, nil
}

// The helpers below rely on the data being valid JSON.
func space(data []byte, i int) int {
	for data[i] == ' ' || data[i] == '\t' || data[i] == '\r' || data[i] == '\n' {
		i++
	}
	return i
}

func stringEnd(data []byte, i int) int {
	for i++; data[i] != '"'; i++ {
		if data[i] == '\\' {
			i++
		}
	}
	return i + 1
}

func valueEnd(data []byte, i int) int {
	switch data[i] {
	case '"':
		return stringEnd(data, i)
	case '{', '[':
		for depth := 0; ; i++ {
			switch data[i] {
			case '"':
				i = stringEnd(data, i) - 1
			case '{', '[':
				depth++
			case '}', ']':
				if depth--; depth == 0 {
					return i + 1
				}
			}
		}
	default:
		for !strings.ContainsRune(",}] \t\r\n", rune(data[i])) {
			i++
		}
		return i
	}
}
