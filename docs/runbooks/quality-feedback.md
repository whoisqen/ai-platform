# Turn a bad answer into a test question

1. Find the record of the rated answer and note its model, prompt and index versions. Recording them is not implemented yet (008 T018, T019).
2. Check that the complaint is right and decide the expected answer.
3. Remove every name, address, customer detail and other personal or confidential data. The repository is public: only made-up data goes in, so rewrite the case rather than copy it.
4. Add the question to a set in `tests/quality/sets/` with a rule and at least one `good` and one `bad` example (`tests/quality/README.md`). A knowledge question also needs an entry in `images/demo-data/questions/questions.json`.
5. Run `make test-quality test-release` and open a pull request.

The next release is checked against the new question.
