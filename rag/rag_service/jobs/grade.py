"""Interactive grading (run on the laptop, no cluster needed): rubric 0/1/2 for every DISTINCT
answer to a valid question across the given versions. Grades are cached by (question, sha256 of the
answer) in <ARTIFACTS_URI>/grades/grades.csv, so an answer repeated across runs or versions is
graded once and grading can be stopped and resumed at any time.

The suggested score counts the question's `datos_clave` found literally in the answer; the human
always confirms (a key fact said with other words, or covered by a correct citation, still counts).

  ARTIFACTS_URI=gs://<project>-rag-artifacts python -m rag_service.jobs.grade --versions v1 v2 v3
  Keys: Enter = accept suggestion | 0/1/2 = score | s = skip for now | q = save and quit
"""

from __future__ import annotations

import argparse
import csv
import io
import textwrap
from datetime import datetime, timezone
from pathlib import Path

from .. import artifacts
from ..config import load_settings
from ..evaluation import parse_runs, suggest_score
from .train import default_questions_path, load_questions

GRADE_FIELDS = ["question_id", "answer_sha256", "score", "grader", "ts", "answer"]


def grades_uri(artifacts_uri: str) -> str:
    return artifacts.join(artifacts_uri, "grades", "grades.csv")


def load_grades(artifacts_uri: str) -> list[dict]:
    uri = grades_uri(artifacts_uri)
    if not artifacts.exists(uri):
        return []
    return list(csv.DictReader(io.StringIO(artifacts.read_text(uri))))


def grades_index(rows: list[dict]) -> dict[tuple[str, str], int]:
    return {(r["question_id"], r["answer_sha256"]): int(r["score"]) for r in rows}


def save_grades(artifacts_uri: str, rows: list[dict]) -> None:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=GRADE_FIELDS)
    writer.writeheader()
    writer.writerows(rows)
    artifacts.write_text(grades_uri(artifacts_uri), buffer.getvalue())


def version_rows(artifacts_uri: str, version_id: str) -> list[dict]:
    uri = artifacts.join(artifacts_uri, "versions", version_id, "eval_runs.csv")
    if not artifacts.exists(uri):
        raise SystemExit(f"{uri} not found: is '{version_id}' a version id (vYYYYMMDD_HHMMSS)?")
    return parse_runs(artifacts.read_text(uri))


def wrap(text: str) -> str:
    return textwrap.fill(text or "", width=110, initial_indent="    ", subsequent_indent="    ")


def ask(suggested: int) -> str:
    while True:
        value = input(f"  Puntaje 0/1/2 [Enter = {suggested}, s = saltear, q = salir]: ").strip().lower()
        if value == "":
            return str(suggested)
        if value in {"0", "1", "2", "s", "q"}:
            return value
        print("  Valor inválido.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--versions", nargs="+", required=True, help="version ids to grade")
    parser.add_argument("--grader", default="scastillo")
    parser.add_argument("--questions", help="CSV path (default: the bundled set)")
    args = parser.parse_args()

    settings = load_settings()
    questions = {q["id"]: q for q in load_questions(Path(args.questions) if args.questions else default_questions_path())}
    grades = load_grades(settings.artifacts_uri)
    done = grades_index(grades)

    pending: dict[tuple[str, str], dict] = {}
    for version_id in args.versions:
        for row in version_rows(settings.artifacts_uri, version_id):
            key = (row["id"], row["answer_sha256"])
            if row["tipo"] != "valida" or key in done or key in pending:
                continue
            pending[key] = row
    ordered = sorted(pending.values(), key=lambda r: (r["id"], r["answer_sha256"]))
    print(f"{len(done)} respuestas ya calificadas; {len(ordered)} distintas pendientes.\n")

    per_question = {qid: [r for r in ordered if r["id"] == qid] for qid in {r["id"] for r in ordered}}
    for n, row in enumerate(ordered, start=1):
        siblings = per_question[row["id"]]
        position = f"respuesta {siblings.index(row) + 1} de {len(siblings)}"
        question = questions.get(row["id"])
        if question is None:
            print(f"  ! {row['id']} is not in the question set: skipped")
            continue
        suggested, found = suggest_score(row["respuesta"], row["abstained"], question["datos_clave"])
        print(f"\n[{n}/{len(ordered)}] {row['id']} · {position}: {question['pregunta']}")
        print("  ESPERADA:\n" + wrap(question["respuesta_esperada"]))
        print(f"  DATOS CLAVE: {' | '.join(question['datos_clave'])}")
        print(f"  ENCONTRADOS LITERALES: {' | '.join(found) or '-'}")
        print("  RESPUESTA:\n" + wrap(row["respuesta"]))
        if row.get("top_sources"):
            print(f"  FUENTES: {row['top_sources']}  (cita la página correcta: {row.get('cita_doc_ok')})")
        value = ask(suggested)
        if value == "q":
            break
        if value == "s":
            continue
        grades.append({
            "question_id": row["id"], "answer_sha256": row["answer_sha256"], "score": value,
            "grader": args.grader, "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "answer": row["respuesta"],
        })
        save_grades(settings.artifacts_uri, grades)  # after every answer: nothing is lost on Ctrl+C

    left = len(ordered) - sum(1 for r in ordered if (r["id"], r["answer_sha256"]) in grades_index(grades))
    print(f"\nGuardado en {grades_uri(settings.artifacts_uri)}. Pendientes: {left}.")


if __name__ == "__main__":
    main()
