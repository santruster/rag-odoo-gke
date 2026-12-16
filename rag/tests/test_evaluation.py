from rag_service.evaluation import compare, suggest_score, summarize_version


def rows(version_scores, latency, rejected=(True, True), runs=1):
    """version_scores: {qid: answer_tag}; grades map tag -> score is built by the caller."""
    out = []
    for run in range(1, runs + 1):
        for qid, sha in version_scores.items():
            out.append({"run": run, "id": qid, "tipo": "valida", "answer_sha256": sha, "abstained": False,
                        "latency_s": latency, "cita_doc_ok": True})
        out.append({"run": run, "id": "f1", "tipo": "fuera", "answer_sha256": "x", "abstained": rejected[0],
                    "latency_s": 0.1, "cita_doc_ok": None})
        out.append({"run": run, "id": "c1", "tipo": "cercana", "answer_sha256": "y", "abstained": rejected[1],
                    "latency_s": latency, "cita_doc_ok": None})
    return out


def test_suggest_score_counts_literal_key_facts():
    assert suggest_score("Andá a Ajustes y activá Márgenes", False, ["márgenes", "ajustes"])[0] == 2
    assert suggest_score("Activá Márgenes", False, ["márgenes", "ajustes"])[0] == 1
    assert suggest_score("No sé", False, ["márgenes"])[0] == 0
    assert suggest_score("Ajustes y Márgenes", True, ["márgenes"])[0] == 0
    assert suggest_score("Poné Cantidades entregadas", False, ["Facturar lo entregado/Cantidades entregadas"])[0] == 2


def test_rag_replaces_baseline_despite_higher_latency_within_slo():
    grades = {("q1", "b1"): 0, ("q2", "b2"): 0, ("q1", "r1"): 2, ("q2", "r2"): 1}
    old = summarize_version("v1", "baseline", False, rows({"q1": "b1", "q2": "b2"}, 8, (False, False)), grades)
    new = summarize_version("v2", "rag-v1", True, rows({"q1": "r1", "q2": "r2"}, 80), grades)
    decision = compare(new, old)
    assert decision["criteria"]["5_latency"]["same_architecture"] is False
    assert decision["replace"] is True


def test_same_architecture_latency_regression_blocks():
    grades = {("q1", "a"): 1, ("q2", "b"): 1, ("q1", "c"): 2, ("q2", "d"): 2}
    old = summarize_version("v1", "rag-v1", True, rows({"q1": "a", "q2": "b"}, 50), grades)
    new = summarize_version("v2", "rag-v2", True, rows({"q1": "c", "q2": "d"}, 70), grades)
    decision = compare(new, old)
    assert decision["criteria"]["1_delta"]["pass"]
    assert not decision["criteria"]["5_latency"]["pass"]
    assert decision["replace"] is False


def test_fewer_rejections_block():
    grades = {("q1", "a"): 0, ("q1", "c"): 2}
    old = summarize_version("v1", "rag-v1", True, rows({"q1": "a"}, 50, (True, True)), grades)
    new = summarize_version("v2", "rag-v2", True, rows({"q1": "c"}, 50, (True, False)), grades)
    assert compare(new, old)["criteria"]["4_rejections"]["pass"] is False


def test_ungraded_answers_are_reported():
    summary = summarize_version("v1", "rag-v1", True, rows({"q1": "a"}, 50), {})
    assert summary.ungraded == [("q1", "a")]


def test_latency_uses_only_the_first_run():
    cold = rows({"q1": "a"}, 40, runs=1)
    cached = [dict(r, run=2, latency_s=10) for r in cold]
    summary = summarize_version("v1", "rag-v1", True, cold + cached, {("q1", "a"): 1})
    assert summary.p95_valid_nearby == 40
