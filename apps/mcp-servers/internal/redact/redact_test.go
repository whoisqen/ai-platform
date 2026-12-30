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
	s, q := secret, `"`
	tg := "123456789:" + strings.Repeat("Ab3d", 9)
	for name, c := range map[string]struct{ line, hidden string }{
		"db pass":              {"DB_PASS=" + s + " up", s},
		"root pass":            {"MYSQL_ROOT_PASS=" + s, s},
		"sshpass env":          {"SSHPASS=" + s + " sshpass -e ssh h", s},
		"query pass":           {"GET /x?a=1&pass=" + s + "&b=2", s},
		"query pass first":     {"GET /x?pass=" + s, s},
		"curl attached":        {"curl -" + "uadmin:" + s + " h.example", s},
		"curl bundled":         {"curl -s" + "u admin:" + s + " h.example", s},
		"curl continued":       {"curl -s \\\n  -" + "u admin:" + s + " h.example", s},
		"curl value continued": {"curl -" + "u \\\n  admin:" + s + " h.example", s},
		"docker attached":      {"docker login -u a -p" + s + " ghcr.io", s},
		"name value":           {`{"name":"DB_PASSWORD","value":"` + s + q + `}`, s},
		"name value pretty":    {"{\n  \"name\": \"API_TOKEN\",\n  \"value\": \"" + s + "\"\n}", s},
		"name value escaped":   {`{"m":"{\"name\":\"DB_PASS\",\"value\":\"` + s + `\"}"}`, s},
		"name value header":    {`{"name":"Authorization","value":"Basic ` + s + `"}`, s},
		"name value yaml":      {"- name: DB_PASSWORD\n  value: " + s, s},
		"name value yaml q":    {"- name: \"CLIENT_SECRET\"\n  value: '" + s + "'", s},
		"header array":         {`{"Authorization":["Basic ` + s + `"]}`, s},
		"password array":       {`{"password":["` + s + `"]}`, s},
		"array second":         {`{"token":["aaaa", "` + s + `"],"n":1}`, s},
		"array pretty":         {"{\"Cookie\": [\n  \"sid=" + s + "\"\n]}", s},
		"array escaped":        {`{"m":"{\"password\":[\"` + s + `\"]}"}`, s},
		"array cut":            {`{"password":["` + s, s},
		"encryption key":       {"ENCRYPTION_KEY=" + s, s},
		"gitlab token":         {"using glp" + "at-" + long, long},
		"curl cookie":          {"curl -b sid=" + s + " h.example", s},
		"curl cookie quoted":   {`curl -b "a=1; sid=` + s + `" h.example`, s},
		"curl cookie long":     {"curl --cookie 'sid=" + s + "' h.example", s},
		"curl cookie bundled":  {"curl -sb sid=" + s + " h.example", s},
		"telegram":             {"POST https://api.telegram.org/bot" + tg + "/sendMessage", tg},
		"name value comma":     {"- name: DB_PASSWORD\n  value: ab,}" + s, s},
		"name value block":     {"- name: DB_PASSWORD\n  value: |-\n    " + s, s},
		"yaml block key":       {"password: |\n  " + s, s},
		"yaml list value":      {"password:\n  - " + s, s},
		"docker continued":     {"docker login -u a \\\n  -p " + s + " ghcr.io", s},
		"mysql continued":      {"mysql -u root \\\n  -p" + s + " app", s},
		"redis continued":      {"redis-cli -h r \\\n  -a " + s + " ping", s},
	} {
		cases[name] = c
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
		`{"password":["` + secret + `","` + secret + `"],"user":"a"}`:      `{"password":["` + Mask + `","` + Mask + `"],"user":"a"}`,
		`{"name":"DB_PASSWORD","value":"` + secret + `","n":1}`:            `{"name":"DB_PASSWORD","value":"` + Mask + `","n":1}`,
		"- name: DB_PASS\n  value: " + secret + "\n- name: A\n  value: b":  "- name: DB_PASS\n  value: " + Mask + "\n- name: A\n  value: b",
		"password:\n  - " + secret + "\nuser: a":                           "password:\n  - " + Mask + "\nuser: a",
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
		"bypass=true compass=north",
		"--- PASS: TestX (0.00s)",
		"tests pass: 12",
		"sshpass: command not found",
		"curl -b cookies.txt -c jar.txt https://a.example",
		"curl -sS --url https://a.example/health",
		"curl https://a.example\nsort -u a:b",
		"curl https://a.example\n&& id -u",
		`{"name":"LOG_LEVEL","value":"debug"}`,
		"- name: MAX_TOKENS\n  value: 128",
		"- name: DB_PASSWORD\n  valueFrom:\n    secretKeyRef:\n      name: db",
		`{"tags":["a","b"],"password_policy":["min"]}`,
		"GET https://a.example/bot/status 200",
		"docker login ghcr.io -u robot --password-stdin",
	} {
		if got := Text(line); got != line {
			t.Errorf("Text(%q) = %q", line, got)
		}
	}
}

func TestCommandArgumentSecrets(t *testing.T) {
	const canary = "Zq8canary41"
	for _, in := range []string{
		"aws configure set aws_secret_access_key " + canary,
		"kubectl create secret generic x --from-literal=db=" + canary,
		"curl -H Authorization:token\\ " + canary + " https://example.test",
		"openssl req -new -passin pass:" + canary,
		"openssl req -passout pass:" + canary + " -x509",
		"export NPM_AUTH=" + canary,
		"openssl enc -aes-256-cbc -k " + canary + " -in a",
		"zip -r -P " + canary + " a.zip dir",
		"unzip -P" + canary + " a.zip",
		"htpasswd -b users bob " + canary,
		"htpasswd -nbB bob " + canary + " > users",
		"gh secret set NAME -b " + canary,
		"gh secret set NAME --body=" + canary,
		"mariadb -p" + canary + " app",
		"vault kv put secret/x db=" + canary,
		"bao kv patch secret/x user=a db=" + canary,
		"wrangler secret bulk --value=" + canary,
	} {
		if got := Text(in); strings.Contains(got, canary) {
			t.Errorf("secret kept in %q", got)
		}
	}
}
