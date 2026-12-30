"""Whether search returned the document that a knowledge question expects (FR-008)."""

import json
import pathlib

QUESTIONS = pathlib.Path(__file__).resolve().parents[2] / "images" / "demo-data" / "questions" / "questions.json"


def questions():
    return {q["id"]: q for q in json.loads(QUESTIONS.read_text(encoding="utf-8"))}


def expected(sets):
    """Returns {(set, question id): document} for documents of the set's own department."""
    known, found = questions(), {}
    for data in sets:
        for question in data["questions"]:
            source = known[question["ref"]]["source"] if "ref" in question else None
            if source and source.split("/")[0] == data["role"]:
                found[data["set"], question["id"]] = source
    return found


def evaluate(sets, sources):
    """Builds the retrieval entries of result.schema.json from {question id: [retrieved documents]}."""
    entries = []
    for (name, question_id), document in expected(sets).items():
        if question_id not in sources:
            raise ValueError(f"no search result for question {question_id}")
        entries.append({"question_id": question_id, "set": name, "found": document in sources[question_id]})
    return entries
