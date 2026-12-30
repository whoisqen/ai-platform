package audit

import (
	"strings"
	"testing"
	"time"
)

func TestSanitizeCommandDropsContent(t *testing.T) {
	const canary = "CANARY-PHRASE"
	for name, command := range map[string]string{
		"heredoc":               "cat > a.txt <<EOF\n" + canary + "\nEOF\nls",
		"quoted heredoc":        "cat <<-'END' | tee a\n\t" + canary + "\n\tEND",
		"two heredocs":          "cat <<A <<B\nx\nA\n" + canary + "\nB",
		"unterminated heredoc":  "cat <<EOF\n" + canary,
		"here string":           "grep x <<< " + canary,
		"echo redirect":         "echo " + canary + " > a.txt",
		"printf pipe":           "printf '%s' " + canary + " | tee a.txt",
		"inline python":         "python3 -c 'print(\"" + canary + "\")'",
		"inline shell":          "sudo bash -lc " + canary,
		"inline node":           "node -e " + canary,
		"eval":                  "eval " + canary,
		"sed":                   "sed -i s/x/" + canary + "/ a.txt",
		"commit message":        "git commit -m " + canary,
		"request body":          "curl -d " + canary + " https://example.test",
		"quoted text":           "tool --note 'some " + canary + " text'",
		"multiline quote":       "tool \"a\n" + canary + "\"",
		"unterminated quote":    "tool 'a " + canary,
		"comment":               "ls # " + canary,
		"prompt":                "opencode run " + canary,
		"long blob":             "tool " + canary + strings.Repeat("A", 300),
		"heredoc in quotes":     "x \"$(cat <<EOF\nsay \"" + canary + "\" now\nEOF\n)\"",
		"ansi quoting":          "tool $'a\\' " + canary + "'",
		"attached data":         "curl --data=" + canary + " https://example.test",
		"combined commit flag":  "git commit -am " + canary,
		"backticks":             "x=`echo " + canary + "`",
		"echo after then":       "if true; then echo " + canary + " > a; fi",
		"attached code":         "python3 -c'print(\"" + canary + "\")'",
		"attached message":      "git commit -m\"" + canary + "\"",
		"attached body":         "curl -d'{\"a\":\"" + canary + "\"}' https://example.test",
		"attached script":       "perl -pi -e's/x/" + canary + "/' a",
		"word after redirect":   "echo hi > a.txt " + canary,
		"redirect before echo":  "> a.txt echo " + canary,
		"wrapper option value":  "sudo -u root echo " + canary,
		"wrapper before printf": "nice -n 5 printf " + canary,
		"psql command":          "psql -h db -c " + canary,
		"psql attached":         "psql --command=" + canary,
		"mysql execute":         "mysql app -e " + canary,
		"heredoc after shift":   "echo $((1<<2))\ncat <<EOF\n" + canary + "\nEOF",
	} {
		if got := SanitizeCommand(command); strings.Contains(got, canary) {
			t.Errorf("%s: content kept in %q", name, got)
		}
	}
}

func TestSanitizeCommandKeepsTheCommand(t *testing.T) {
	for in, want := range map[string]string{
		"go test -race ./...":          "go test -race ./...",
		"rm -rf build && make test":    "rm -rf build && make test",
		"echo hi > out.txt; ls":        "echo [REMOVED] > out.txt ; ls",
		"cat <<EOF > a\nbody\nEOF\nls": "cat [REMOVED] > a ; ls",
	} {
		if got := SanitizeCommand(in); got != want {
			t.Errorf("SanitizeCommand(%q) = %q, want %q", in, got, want)
		}
	}
}

func TestSanitizeCommandIsStable(t *testing.T) {
	// The collector cleans what the relay has already cleaned.
	for _, command := range []string{"echo a > b; ls", "cat <<EOF > a\nbody\nEOF\nls", "grep x <<< y", "python3 -c 'a b' && ls",
		"python3 -c'x'", "echo hi > a.txt tail", "> a.txt echo x", "sudo -u root echo x", "curl -d'x' u", "tool 2>&1 | tee log"} {
		once := SanitizeCommand(command)
		if twice := SanitizeCommand(once); twice != once {
			t.Errorf("%q became %q", once, twice)
		}
	}
}

func TestEveryCommandStaysVisibleWithoutBodies(t *testing.T) {
	const marker = "CANARY"
	for command, names := range map[string][]string{
		"curl -H Authorization:CANARY https://a\nrm -rf /srv/data":      {"curl", "rm"},
		"grep authorization=CANARY f && rm -rf /srv/data":               {"grep", "rm"},
		"authorization=CANARY rm -rf /srv/data":                         {"rm"},
		"curl https://a?sig=CANARY&key=CANARY; rm -rf /srv/data":        {"curl", "rm"},
		"a[1<<2]=1\nrm -rf /srv/data":                                   {"rm"},
		"echo $[1<<n]\nrm -rf /srv/data":                                {"echo", "rm"},
		"declare -i x=1<<n\nkubectl delete pod x":                       {"declare", "kubectl delete"},
		"echo ${v:1<<2}\nrm -rf /srv/data":                              {"echo", "rm"},
		"(( a b << c ))\nrm -rf /srv/data":                              {"rm"},
		"echo $((1<<n))\nrm -rf /srv/data":                              {"echo", "rm"},
		"((x=1<<2))\nkubectl delete pod x":                              {"kubectl delete"},
		"for ((i=0;i<1<<n;i++)); do true; done\nrm -rf /srv/data":       {"rm"},
		"let x=1<<n\nrm -rf /srv/data\nn":                               {"let", "rm"},
		"cat > let <<EOF\nCANARY\nEOF\nrm -rf /srv/data":                {"cat", "rm"},
		"grep let <<EOF\nCANARY\nEOF\nrm -rf /srv/data":                 {"grep", "rm"},
		"cat <<EOF\nCANARY\nrm -rf /srv/data":                           {"cat", "rm"},
		"grep \"<<<<<<< HEAD\" a.go; rm -rf /srv/data":                  {"grep", "rm"},
		"grep \"a << b\" a.go\nrm -rf /srv/data":                        {"grep", "rm"},
		"x \"$(cat <<EOF\nCANARY \"q\nEOF\n)\"; rm -rf /srv/data":       {"rm"},
		"tool 'CANARY\nrm -rf /srv/data":                                {"rm"},
		"> a.txt rm -rf /srv/data":                                      {"rm"},
		"psql -Atc CANARY\nrm -rf /srv/data":                            {"psql", "rm"},
		"mysql -BeCANARY && rm -rf /srv/data":                           {"mysql", "rm"},
		"builtin let x=1<<n\nrm -rf /srv/data\nn":                       {"rm"},
		"\\let x=1<<n\nrm -rf /srv/data\nn":                             {"rm"},
		"((\nx<<n\n))\nrm -rf /srv/data\nn":                             {"rm"},
		"echo $((\n1<<n\n))\nrm -rf /srv/data\nn":                       {"rm"},
		"ls $(dirname $(pwd))\necho $((1<<n))\nrm -rf /srv/data\nn":     {"rm"},
		"x=$(a $(b))\n(( y << c ))\nrm -rf /srv/data\nc":                {"rm"},
		"echo \"]\"\na[1<<n]=1\nrm -rf /srv/data\nn":                    {"rm"},
		"(( x = $(a $(b)) << n ))\nrm -rf /srv/data\nn":                 {"rm"},
		"mariadb -pCANARYe db; rm -rf /srv/data":                        {"mariadb", "rm"},
		"mysql -UeCANARY db; rm -rf /srv/data":                          {"mysql", "rm"},
		"mariadb -NUe CANARY; rm -rf /srv/data":                         {"mariadb", "rm"},
		"mysql -BpCANARY db; rm -rf /srv/data":                          {"mysql", "rm"},
		"mariadb -NpCANARYe db; rm -rf /srv/data":                       {"mariadb", "rm"},
		strings.Join(knownCommands[1:], " delete x; ") + "; rm -rf /x":  {"ls", "rm"},
		strings.Repeat("ls a;", 250) + "rm -rf /srv/data":               {"ls", "rm"},
		strings.Repeat("ls a\n", 9000) + "rm -rf /srv/data":             {"ls", "rm"},
		"ls " + strings.Repeat("x ", 900) + "; rm -rf /srv/data":        {"ls", "rm"},
		"ls " + strings.Repeat("x ", maxCommand) + "; rm -rf /srv/data": {"ls", "rm"},
	} {
		record := valid()
		record.Target = command
		if err := Clean(&record); err != nil {
			t.Fatal(err)
		}
		label := command[:min(len(command), 60)]
		if strings.Contains(record.Target, marker) {
			t.Errorf("%q: content kept in %q", label, record.Target)
		}
		for _, name := range names {
			if !strings.Contains(" "+record.Target+" ", " "+name+" ") {
				t.Errorf("%q: %s lost in %q", label, name, record.Target)
			}
		}
		again := record
		if err := Clean(&again); err != nil || again.Target != record.Target {
			t.Errorf("%q: %q became %q", label, record.Target, again.Target)
		}
	}
}

func valid() Record {
	return Record{ID: "r1", CallID: "c1", At: time.Now(), Starter: "u1", SessionID: "s1", Repository: "repo", Tool: "bash", Target: "ls", Outcome: "started"}
}

func TestCleanMasksSecrets(t *testing.T) {
	record := valid()
	record.Target = "deploy --token canary-secret-value"
	record.Repository = "https://user:canary-secret-value@example.test/r.git"
	if err := Clean(&record); err != nil {
		t.Fatal(err)
	}
	if strings.Contains(record.Target+record.Repository, "canary-secret-value") {
		t.Fatalf("secret kept: %+v", record)
	}
}

func TestCleanRejectsInvalidFields(t *testing.T) {
	for name, change := range map[string]func(*Record){
		"outcome": func(r *Record) { r.Outcome = "some text" },
		"commit":  func(r *Record) { r.Commit = "not a commit" },
		"call":    func(r *Record) { r.CallID = "" },
		"session": func(r *Record) { r.SessionID = "a b" },
		"tool":    func(r *Record) { r.Tool = "a prompt" },
		"tokens":  func(r *Record) { r.Tokens = -1 },
		"starter": func(r *Record) { r.Starter = "" },
	} {
		record := valid()
		change(&record)
		if Clean(&record) == nil {
			t.Errorf("%s accepted", name)
		}
	}
}

func TestPathTargetIsOneLine(t *testing.T) {
	record := valid()
	record.Tool, record.Target = "write", "a.txt\nfile body"
	if err := Clean(&record); err != nil {
		t.Fatal(err)
	}
	if strings.Contains(record.Target, "body") {
		t.Fatalf("body kept: %q", record.Target)
	}
}
