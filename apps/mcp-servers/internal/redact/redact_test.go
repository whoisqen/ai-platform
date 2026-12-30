package redact

import (
	"strings"
	"testing"
)

// secret holds no word that a rule looks for, and token shapes are joined so scanners stay quiet.
const secret = "Zq9v" + "Lm2K"

func TestMasksSecrets(t *testing.T) {
	long := strings.Repeat("Ab3d", 10)
	jwt := "ey" + "JhbGciOiJIUzI1NiJ9." + "ey" + "JzdWIiOiIxIn0." + "c2lnbmF0dXJlc2ln"
	cases := map[string]struct{ line, hidden string }{
		"env assignment":        {"DB_PASSWORD=" + secret + " starting", secret},
		"export quoted":         {`export API_KEY="` + secret + ` with spaces"`, "with spaces"},
		"single quoted":         {`client_secret='` + secret + `'`, secret},
		"yaml":                  {"  password: " + secret, secret},
		"json":                  {`{"user":"a","password":"` + secret + `","n":1}`, secret},
		"json escaped quote":    {`{"token":"ab\"` + secret + `"}`, secret},
		"json in json":          {`{"msg":"{\"password\":\"` + secret + `\"}"}`, secret},
		"camel case":            {`accessToken=` + secret, secret},
		"go map":                {`map[secret:` + secret + `]`, secret},
		"long flag space":       {"run --password " + secret + " --port 1", secret},
		"long flag equals":      {"run --api-key=" + secret, secret},
		"long flag quoted":      {`run --token "` + secret + ` tail"`, "tail"},
		"single dash flag":      {"tool -password " + secret, secret},
		"argv array":            {`command=["login","--password","` + secret + `"]`, secret},
		"go argv":               {`args: [login --password ` + secret + `]`, secret},
		"env before command":    {"PGPASSWORD=" + secret + " psql -h db", secret},
		"sh -c":                 {`sh -c 'mysql -u root -p` + secret + ` app'`, secret},
		"mysqldump":             {"mysqldump -h db -p" + secret + " app", secret},
		"sshpass":               {"sshpass -p " + secret + " ssh host", secret},
		"redis-cli":             {"redis-cli -h r -a " + secret + " ping", secret},
		"curl user":             {"curl -s -" + "u admin:" + secret + " https://x.example", secret},
		"curl user quoted":      {`curl --us` + `er 'admin:` + secret + `' x.example`, secret},
		"docker login":          {"docker login -u a -p " + secret + " ghcr.io", secret},
		"echo pipe":             {"echo " + secret + " | docker login --password-stdin", secret},
		"curl header":           {`curl -H "Authorization: Bearer ` + secret + `" x`, secret},
		"basic header":          {"Authorization: Basic " + secret + "==", secret},
		"other scheme header":   {"authorization=token " + secret, secret},
		"api key header":        {"X-API-Key: " + secret, secret},
		"bare bearer":           {"sent Bearer " + secret + " upstream", secret},
		"cookie":                {"Cookie: session=" + secret + "; theme=dark", secret},
		"set cookie":            {"Set-Cookie: sid=" + secret + "; Path=/", secret},
		"url userinfo":          {"dial postgres://app:" + secret + "@db:5432/x failed", secret},
		"url password only":     {"redis://:" + secret + "@cache:6379", secret},
		"url token user":        {"git clone https://" + secret + "@git.example/r.git", secret},
		"url at in password":    {"amqp://u:p@" + secret + "@mq/v", secret},
		"url slash in password": {"postgres://u:ab/" + secret + "@db/x", secret},
		"url hash in password":  {"postgres://u:ab#" + secret + "@db/x", secret},
		"two urls":              {"a=http://h.example/ b=https://u:" + secret + "@h2.example/", secret},
		"url in json":           {`{"url":"https://u:` + secret + `@h.example/p"}`, secret},
		"query token":           {"GET /cb?access_token=" + secret + "&x=1", secret},
		"query signature":       {"https://s3.example/o?X-Amz-Signature=" + secret, secret},
		"query sig":             {"https://a.example/b?sv=1&sig=" + secret + "%3D", secret},
		"query key":             {"https://a.example/b?key=" + secret, secret},
		"webhook url":           {"post https://hooks." + "slack.com/services/T000/B000/" + secret, secret},
		"jwt":                   {"got " + jwt + " from client", jwt},
		"github token":          {"using gh" + "p_" + long, long},
		"github pat":            {"using github_" + "pat_" + long, long},
		"aws key id":            {"id AK" + "IAABCDEFGHIJKLMNOP end", "ABCDEFGHIJKLMNOP"},
		"slack token":           {"xox" + "b-123456-" + long, long},
		"sk key":                {"key sk" + "-proj-" + long, long},
		"vault token":           {"token hv" + "s." + long, long},
		"private key":           {"-----BEGIN RSA PRIVATE " + "KEY-----\n" + long + "\n-----END RSA PRIVATE " + "KEY-----\nafter", long},
		"private key escaped":   {`{"k":"-----BEGIN PRIVATE ` + `KEY-----\n` + long + `\n-----END PRIVATE ` + `KEY-----"}`, long},
		"private key cut":       {"-----BEGIN OPENSSH PRIVATE " + "KEY-----\n" + long, long},
		"private key only end":  {long + "\n-----END PRIVATE " + "KEY-----", long},
	}
	for name, c := range cases {
		t.Run(name, func(t *testing.T) {
			got := Text(c.line)
			if strings.Contains(got, c.hidden) || !strings.Contains(got, Mask) {
				t.Errorf("Text(%q) = %q", c.line, got)
			}
			if again := Text(got); again != got {
				t.Errorf("not idempotent: %q then %q", got, again)
			}
		})
	}
}

func TestKeepsContext(t *testing.T) {
	cases := map[string]string{
		"level=info DB_PASSWORD=" + secret + " db=app\nnext line":          "level=info DB_PASSWORD=" + Mask + " db=app\nnext line",
		`{"password":"` + secret + `","user":"a"}`:                         `{"password":"` + Mask + `","user":"a"}`,
		"postgres://app:" + secret + "@db:5432/x":                          "postgres://" + Mask + "@db:5432/x",
		"/cb?token=" + secret + "&page=2":                                  "/cb?token=" + Mask + "&page=2",
		`curl -H "Authorization: Bearer ` + secret + `" https://a.example`: `curl -H "Authorization: ` + Mask + `" https://a.example`,
	}
	for line, want := range cases {
		if got := Text(line); got != want {
			t.Errorf("Text(%q) = %q, want %q", line, got, want)
		}
	}
}

func TestLeavesOrdinaryLines(t *testing.T) {
	for _, line := range []string{
		"",
		"password authentication failed for user \"app\"",
		"request max_tokens=128 prompt_tokens: 40 total_tokens=168",
		"token expired, refreshing",
		"pulled ghcr.io/a/b@sha256:" + strings.Repeat("a1", 32),
		"commit " + strings.Repeat("0f", 20),
		"GET https://a.example/path?page=2&sort=name 200",
		"docker run -p 8080:80 nginx",
		"mkdir -p /var/lib/app && ssh -p 22 host",
		"sort -u names.txt; git push -u origin main",
		"mail to ops@example.com: http://h.example/@user",
		"secretName: tls-cert is missing",
		"GET http://h.example:8080/a@b 200",
	} {
		if got := Text(line); got != line {
			t.Errorf("Text(%q) = %q", line, got)
		}
	}
}
