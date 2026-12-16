"""The factory definition (Open Factory Spec v0.1) is valid, matches the runtime, and drives prompts."""

import shutil

import pytest
import yaml

from raf import factory_spec
from raf.factory_spec import check_against_runtime, load

from .conftest import ROOT


@pytest.fixture
def tree(tmp_path):
    dst = tmp_path / "factory"
    shutil.copytree(ROOT / "factory", dst)
    return dst


def edit_yaml(path, fn):
    data = yaml.safe_load(path.read_text())
    fn(data)
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True))


def test_definition_is_valid_and_matches_runtime():
    spec = load(ROOT / "factory")
    assert spec.errors == []
    assert check_against_runtime(spec) == []
    assert spec.factory["schemaVersion"] == "0.1"
    assert [w for w, x in spec.workers.items() if x.role == "foreman"] == ["foreman"]
    g = spec.graph()
    assert {n["id"] for n in g["nodes"]} == {"intake", "diagnose", "test", "review", "explain", "apply", "verify",
                                             "transport", "close", "handover"}
    assert {n["id"]: [x["name"] for x in n["gates"]] for n in g["nodes"] if n["gates"]} == {
        "explain": ["approval"], "apply": ["sap_change"], "transport": ["release"]}


def test_official_schema_rejects_unknown_keys(tree):
    edit_yaml(tree / "factory.yaml", lambda d: d.update(colour="blue"))
    assert any("colour" in e for e in load(tree).errors)


def test_invariants(tree):
    (tree / "workers" / "intake" / "worker.md").write_text(
        (tree / "workers" / "intake" / "worker.md").read_text().replace("workerRole: triage", "workerRole: foreman"))
    edit_yaml(tree / "factory.yaml", lambda d: d["blueprint"]["stages"]["close"].update(to="close"))
    errs = load(tree).errors
    assert any("exactly one worker must declare workerRole: foreman" in e for e in errs)


def test_unreachable_end_and_bad_prompt_file(tree):
    def mutate(d):
        for s in ("close", "handover"):
            d["blueprint"]["stages"][s]["to"] = "intake"
        d["blueprint"]["stages"]["test"]["prompt"] = {"file": "../../etc/passwd"}
    edit_yaml(tree / "factory.yaml", mutate)
    errs = load(tree).errors
    assert "end is not reachable from start" in errs
    assert any("prompt file" in e for e in errs)


def test_runtime_mismatch_is_reported(tree):
    def mutate(d):
        d["blueprint"]["stages"]["test"]["to"] = "explain"  # skips the reviewer
        d["blueprint"]["stages"]["explain"].pop("gates")
    edit_yaml(tree / "factory.yaml", mutate)
    spec = load(tree)
    assert spec.errors == []  # still a valid Open Factory Spec...
    problems = check_against_runtime(spec)  # ...but not the process the runtime implements
    assert any("never takes" in p for p in problems) and any("gates" in p for p in problems)


def test_current_refuses_an_invalid_definition(tree, monkeypatch):
    edit_yaml(tree / "factory.yaml", lambda d: d.update(schemaVersion="9.9"))
    monkeypatch.setenv("RAF_FACTORY_DIR", str(tree))
    factory_spec.current.cache_clear()
    try:
        with pytest.raises(factory_spec.FactorySpecError, match="schemaVersion"):
            factory_spec.current()
    finally:
        monkeypatch.delenv("RAF_FACTORY_DIR")
        factory_spec.current.cache_clear()


def test_worker_md_drives_prompt_and_model(tree, monkeypatch):
    md = tree / "workers" / "reviewer" / "worker.md"
    md.write_text(md.read_text().replace("workerRole: review", "workerRole: review\nmodel: \"~openai/gpt-sol-latest\""))
    monkeypatch.setenv("RAF_FACTORY_DIR", str(tree))
    factory_spec.current.cache_clear()
    try:
        from raf.agent.crew import _station_model, station_prompt

        assert _station_model("reviewer", "~google/gemini-flash-latest") == "~openai/gpt-sol-latest"
        assert _station_model("tester", "~google/gemini-flash-latest") == "~google/gemini-flash-latest"
        monkeypatch.setenv("RAF_MODEL_REVIEWER", "~x/y")
        assert _station_model("reviewer", "z") == "~x/y"
        assert station_prompt("reviewer") == factory_spec.current().workers["reviewer"].prompt
    finally:
        monkeypatch.delenv("RAF_FACTORY_DIR")
        factory_spec.current.cache_clear()
