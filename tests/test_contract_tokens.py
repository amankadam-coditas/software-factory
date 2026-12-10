from pathlib import Path

from backend.core.contract_tokens import coverage, extract, missing_from

FEATURE = (
    "Add a `multiply(a, b)` function to calc/ops.py and export it from `calc`. "
    "Add an endpoint GET /api/stats/{user_id} that returns 404 when the user is missing, "
    'with the error "User not found". The CLI gets a --dry-run flag; set MAX_RETRY_COUNT '
    "to 3. Use the UserProfile class, the getUserName helper and the parse_config function. "
    "Don't break JavaScript or the API, and keep 'legacy_mode' working."
)


def tokens(text, source="feature"):
    return {(t.token, t.kind) for t in extract(text, source)}


def test_sample_feature_yields_expected_tokens():
    got = tokens(FEATURE)
    assert got == {
        ("multiply(a, b)", "code"), ("calc/ops.py", "file"), ("calc", "code"),
        ("GET /api/stats/{user_id}", "endpoint"), ("/api/stats/{user_id}", "url_path"),
        ("user_id", "snake_case"), ("404", "status_code"), ("User not found", "string"),
        ("--dry-run", "flag"), ("MAX_RETRY_COUNT", "ALL_CAPS"), ("UserProfile", "PascalCase"),
        ("getUserName", "camelCase"), ("parse_config", "snake_case"),
        ("legacy_mode", "string"),
    }


def test_drops_prose_numbers_and_duplicates():
    toks = extract("Retry 3 times. The API returns JSON over HTTP. `parse_config` and "
                   "parse_config again. Don't do it; it's fine.")
    names = [t.token for t in toks]
    assert names == ["parse_config"]
    assert "3" not in names


def test_status_code_needs_http_context():
    assert ("201", "status_code") in tokens("respond with status 201 on success")
    assert not any(k == "status_code" for _, k in tokens("there are 250 apples in the box"))


def test_source_is_recorded():
    assert {t.source for t in extract("add `foo_bar`", "cr-2")} == {"cr-2"}


def test_coverage_marks_missing(tmp_path: Path):
    (tmp_path / "calc").mkdir()
    (tmp_path / "calc" / "ops.py").write_text(
        "def multiply(a: float, b: float) -> float:\n    return a * b\n", encoding="utf-8")
    toks = extract("Add `multiply(a, b)` in calc/ops.py, raise MathError and use "
                   "parse_config.")
    diff = "+++ b/calc/ops.py\n+def multiply(a: float, b: float) -> float:\n+    MathError\n"
    rep = coverage(toks, diff, tmp_path, ["calc/ops.py"])
    assert set(rep.present) == {"multiply(a, b)", "calc/ops.py", "MathError"}
    assert rep.missing == ["parse_config"]
    assert not rep.complete


def test_coverage_endpoint_as_decorator(tmp_path: Path):
    (tmp_path / "app.py").write_text('@app.get("/api/stats/{user_id}")\ndef s(user_id): ...\n',
                                     encoding="utf-8")
    toks = [t for t in extract("Add GET /api/stats/{user_id}.") if t.kind == "endpoint"]
    assert coverage(toks, "", tmp_path, ["app.py"]).complete
    toks = [t for t in extract("Add DELETE /api/stats/{user_id}.") if t.kind == "endpoint"]
    assert not coverage(toks, "", tmp_path, ["app.py"]).complete


def test_missing_from_plan_contracts():
    toks = extract("Add `foo_bar` and BazQux.")
    assert missing_from(toks, "The function foo_bar exists.") == ["BazQux"]
