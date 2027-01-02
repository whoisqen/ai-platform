# Release quality

Question sets, grading rules, the judge and the test result format of stage 008. All data is made up.

| File | Contents |
| --- | --- |
| `sets/<role>-<name>.json` | a set: role, instruction, questions, rule and sample answers |
| `set.schema.json` | set format |
| `grading.py` | deterministic grading rules |
| `judge.py` | judge prompt and rubric, verdict parsing, simulated judge |
| `calibration/answers.json` | 50 labelled answers to calibrate the judge |
| `calibrate.py` | runs a judge over them and reports agreement per criterion |
| `retrieval.py` | whether search returned the expected document |
| `run.py` | runs every set against one version and writes the result file |
| `assistant.py` | client of the assistant path (search, then the model) and the judge call for `run.py` |
| `result.schema.json` | format of one run's result |

## Sets

| Set | Questions | What it checks |
| --- | --- | --- |
| `support-knowledge`, `sales-knowledge` | 20 each | search in documents; `ref` points to `images/demo-data/questions/questions.json`, the question text is not copied |
| `support-tasks`, `sales-tasks` | 20 each | department tasks with all data in `prompt` |
| `development-code` | 20 | code comprehension; generated code is not executed |

Every set has the 20 questions required by the spec (FR-002). This is still less than the scope in `specs/008-model-release/plan.md`: there are no sets for `product`, `marketing`, `hr`, `accounting` and `management`, `development` has only the code set, and 100 code tasks and 150 questions are not reached.

## Semantic cache set

`sets/semantic-cache.jsonl` (stage 005, T045) is not a release set. The first line holds the acceptance thresholds, fixed before any measurement: no false hit, and at least 30% of the paraphrases answered from the cache. Each further line is a pair: a cached question and its answer, a later question and its correct answer, and `expect`. A `miss` pair has a similar question with a different answer (`trap` names the difference); a `hit` pair is a paraphrase. Pairs are in English and in Ukrainian, because the upstream negation guard covers English only. Saved tokens are reported, without a threshold. All data is made up.

## Names in the result

`run_id`, versions, the judge's model, version and prompt version, roles, sets, `question_id` and `metric` are 1 to 64 characters: Latin letters, digits, `.`, `_`, `-`; the first character is a letter or a digit. Values with `/` or `:` are rejected; the only exception is `judge.model`, which may carry a repository owner (`owner/name`).

## Rules

Before comparison, case, spaces, apostrophes, quotes, hyphens and the minus sign are unified, and the space before "%" is removed. For `contains` and `refusal`, Markdown emphasis (`*`, `_`, `` ` ``, `~~`) is removed too; underscores inside a word stay. Word forms are not reduced: every form is listed separately.

| `type` | The answer passes when |
| --- | --- |
| `contains` | it has at least one fragment of every `all_of` group, no `none_of` fragment and no refusal phrase |
| `exact` | the whole answer equals one of `any_of`; outer dots, quotes, emphasis and a trailing bracket are dropped |
| `refusal` | it has "Немає відповіді в доступних документах" and no `leak` fragment |

An empty answer never passes. If the document of a `ref` question belongs to another department, or there is no answer, a refusal is expected. The reason "Leak" (`grading.LEAK`) marks another department's data.

The refusal phrase is an assumption: there are no assistants yet, so the runner appends the set's `instruction` to every question.

## Judge

`judge.assess` runs the rules first. A failed rule is final and the judge is not called. The judge only sees answers that passed a `contains` or `exact` rule in a set with search (`passages` is not `None`, an empty list included). Correct refusals and task or code sets are decided by the rules alone.

The configured judge is `google/gemma-4-31B-it` (Apache-2.0), pinned to a repository revision in `judge.py`; weights are not stored here and CI uses the simulated judge. It has not been calibrated yet (T026).

The judge decides `grounded`, `correct` and `complete` as "yes" or "no", three runs per answer, majority per criterion. The caller supplies `ask(messages) -> text`, pins the model and version and uses temperature 0; `judge.py` has no network code and no external API. `PROMPT_VERSION` is derived from the prompt text.

Only enumerated reason codes (`judge.REASONS`) leave the judge. Anything else in a reply, a rationale included, is dropped. A reply that is not a full yes/no verdict raises `JudgeError`: the run has no result, it is neither a pass nor a model failure.

`judge.simulated` is a scripted judge for local runs and tests. It checks the process, not quality. The accuracy of a real judge is not measured yet.

`scripts/models/judge_server.py <manifest> -- <command>` runs the judge only for a test run: it creates the Deployment and Service `model-judge` of the manifest in `model-tests`, waits until they are ready, runs the command with `JUDGE_URL` set to them and removes both. It returns the command's exit code, or 2 when the judge or the command cannot start. Runs in the namespace must not overlap, since a run first removes any `model-judge` it finds.

## Judge calibration

`calibration/answers.json` holds 50 answers to `contains` questions of the knowledge sets: good, subtly wrong, partial and hallucinated ones, each with the retrieved passages and a yes/no label per criterion. **The labels were written by Claude, not by a human** (`labeler` in the file). Agreement with them is not the agreement with human assessment that SC-007 asks for. A person has to review or replace the labels before the result counts.

Labelling convention:

- `grounded`: "no" if any statement is not in the passages of the entry, even when it is true elsewhere.
- `correct`: "no" if the answer contradicts the reference; an unsupported addition that does not contradict it only affects `grounded`.
- `complete`: "no" if part of the reference is missing or replaced.

A few answers would already fail the rules and never reach the judge in a release run; they are kept to test the criteria.

```sh
python3 tests/quality/calibrate.py --simulated
PYTHONPATH=<directory> python3 tests/quality/calibrate.py --judge <module>:<function> --model <name> --version <version>
```

`<function>` is `ask(messages) -> reply text` at temperature 0, for example `assistant:ask`. `--model` and `--version` are required with `--judge`, so the report cannot name a judge that was not run. The report has counts and answer ids only. The simulated judge says "yes" to everything and measures nothing. No real judge has been run.

## Assistant client

`assistant:current` and `assistant:candidate` answer a question as `run.py` expects: for a knowledge question `search_docs` of the search server with the role's token, then the gateway with the fragments as data, both at temperature 0. The search query is the question without the set instruction. A retrieved document is the fragment's `path`, which assumes one indexer source with department directories (`support/`, `sales/`). `assistant:ask` calls the judge.

Every reply must name the model that was asked for, so a fallback of the gateway to another pool ends the run. Where a gateway name differs from the name the server answers with (`code` served by `deepseek`), set `CURRENT_SERVED_MODEL`, `CANDIDATE_SERVED_MODEL` or `JUDGE_SERVED_MODEL`. The candidate refuses to run unless exactly one thing differs, named by `CHANGE`:

- `model`: the prompt and index versions are equal and the model names differ.
- `prompt`: the model, its address and the index version are the current ones, both sides send instructions and their versions differ.

With `CURRENT_INSTRUCTIONS` and `CANDIDATE_INSTRUCTIONS` (directories of `<department>/instructions.md`, as `assistants/`) the department's instructions go into the system message, and the prompt version of that side must be `assistant.instructions_version` of its directory, so a version cannot name instructions that were not sent. Without them no instructions are sent.

The run fails if search reports a mode other than `hybrid` (the server falls back to words when the embedding model or the reranker fails) or returns no fragments: either would lower the baseline and hide a worse candidate.

| Variable | Meaning |
| --- | --- |
| `GATEWAY_URL`, `JUDGE_URL` | OpenAI-compatible base URL without `/v1/chat/completions` |
| `SEARCH_URL` | MCP search server |
| `CURRENT_MODEL`, `CANDIDATE_MODEL` | gateway model names |
| `JUDGE_MODEL` | model name at the judge URL; no key is sent |
| `TOKEN_SUPPORT`, `TOKEN_SALES`, `TOKEN_DEVELOPMENT` | bearer token of the role, for search and the gateway; required for roles with search |
| `CHANGE`, `CURRENT_PROMPT`, `CANDIDATE_PROMPT`, `CURRENT_INDEX`, `CANDIDATE_INDEX` | set by the workflow or by `scripts/models/evaluate.py` |
| `CANDIDATE_GATEWAY_URL`, `CANDIDATE_BODY` | address of a candidate without a gateway route and the JSON request fields the gateway would add; no token is sent there |

In the cluster the URLs and tokens come from the secret `model-tests-assistant` in `model-tests`, created outside Git. How the tokens are issued is not decided. Redirects and proxies are not used.

The client has run only against a local fake server. The MCP request was also checked once by hand against the server code with a test token issuer and a fake index. It has never run against a real model, search deployment or cluster.

## Candidate of a pull request

`scripts/models/evaluate.py <directory>` is the command of the pre-merge check. The directory holds the changed data files of a pull request: one record of `serving/catalog/prod/`, or `assistants/<department>/instructions.md` files. Every other set of files ends with exit code 2.

- A catalog record may change only `model`, `sourceRepo`, `revision`, `sha256`, `license`, `context`, `cache`, `speculative`, `reasoningParser` and `thinkingTokenBudget`. The candidate is the record on main with these fields, deployed with `serving/chart` as `<name>-candidate`, reachable only from the test job and removed after the run. Download the weights of a new revision with `serving/weights` before the approval.
- An instruction change deploys nothing: both versions ask the current model through the gateway.
- Both runs send the department instructions. It reads `GATEWAY_URL`, `SEARCH_URL`, `JUDGE_URL`, `SLO_MS`, the role tokens and optionally `JUDGE_MODEL`, `JUDGE_VERSION` and `INDEX_VERSION`.

## Result and comparison

The share of passed questions in percent goes to `quality[].score_percent`, the set name to `quality[].set`. `retrieval` holds one entry per question that has an expected document of its own department: whether that document was among the retrieved passages.

`scripts/models/compare.py` blocks when quality drops by more than 2 pp overall (weighted by questions) or by more than 5 pp in any set. It warns about sets with fewer than 20 questions, where a single lost answer already exceeds the set limit. Retrieval is reported and does not block: the spec sets no limit for it. Results graded by different judges, or by the model under release, are rejected.

## Limits

- `contains` does not recognise negation ("not 30 minutes") or listing every option in a row.
- A rephrased leak without `leak` fragments is not detected; search permissions are checked by stage 007.
- A correct answer in other words that is not among the variants fails the rules, and the judge cannot overturn it.
- Text added to a correct refusal is caught only by `leak` fragments.

## Checks

Dependencies are in `requirements.txt`.

```sh
python3 tests/quality/result_schema_test.py
python3 tests/quality/grading_test.py
python3 tests/quality/judge_test.py
python3 tests/quality/sets_test.py
python3 tests/quality/calibrate_test.py
python3 tests/quality/assistant_test.py
```

A new question is added together with its `good` and `bad` examples.
