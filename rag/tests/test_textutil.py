from rag_service.textutil import chunk_sections, normalize, word_windows
from rag_service.versions import PRESETS, build_config


def test_normalize_strips_accents_and_spaces():
    assert normalize("  Facturación   Rápida ") == "facturacion rapida"


def test_word_windows_overlap():
    words = [str(i) for i in range(10)]
    windows = word_windows(words, size=4, overlap=1)
    assert windows[0] == ["0", "1", "2", "3"]
    assert windows[1][0] == "3"
    assert windows[-1][-1] == "9"


def test_short_sections_are_merged_into_the_next_one():
    long_text = " ".join(["palabra"] * 50)
    page = {"rel": "a.html", "title": "Página", "sections": [
        {"anchor": "s1", "heading": "Corta", "text": "muy corta"},
        {"anchor": "s2", "heading": "Larga", "text": long_text},
    ]}
    chunks = chunk_sections([page])
    assert len(chunks) == 1
    assert "muy corta" in chunks[0].text
    assert chunks[0].header == "Página › Larga"


def test_trailing_short_section_is_kept():
    page = {"rel": "a.html", "title": "P", "sections": [{"anchor": "x", "heading": "H", "text": "solo esto"}]}
    chunks = chunk_sections([page])
    assert len(chunks) == 1
    assert chunks[0].anchor == "x"


def test_versions_differ_in_exactly_one_thing():
    v1 = build_config("rag-v1", "m", "e")
    v2 = build_config("rag-v2", "m", "e")
    different = {k for k in PRESETS["rag-v1"] if PRESETS["rag-v1"][k] != PRESETS["rag-v2"][k]}
    assert different <= {"system_prompt", "user_template"}
    assert v1["options"] == v2["options"] == build_config("baseline", "m", "e")["options"]
    assert v1["options"]["temperature"] == 0
    assert v1["prompt_sha256"] != v2["prompt_sha256"]
