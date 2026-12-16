"""Load and validate the factory definition (Open Factory Spec v0.1) in factory/.

The definition is the single source of truth for:
- each worker's prompt (worker.md body) and optional model override (frontmatter `model`);
- the blueprint graph the web interface draws;
- the stage graph the orchestrator must implement (checked by ``check_against_runtime``).

Validation uses the spec's own JSON Schemas (vendored in raf/ofs_schemas, MIT) plus the
cross-file invariants of SPEC.md that schemas cannot express.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

SCHEMA_DIR = Path(__file__).parent / "ofs_schemas"
SCHEMA_BASE = "https://open-factory-spec.local/0.1/"
RESERVED = {"start", "end", "foreman"}


def factory_dir() -> Path:
    if env := os.environ.get("RAF_FACTORY_DIR"):
        return Path(env)
    home = Path(os.environ.get("RAF_HOME", Path(__file__).resolve().parents[2]))
    return home / "factory"


class FactorySpecError(ValueError):
    pass


@dataclass
class Worker:
    name: str
    meta: dict[str, Any]
    prompt: str

    @property
    def role(self) -> str:
        return self.meta.get("workerRole") or "custom"

    @property
    def model(self) -> str | None:
        return self.meta.get("model")


def webhook_names(root: Path | None = None) -> list[str]:
    return sorted(p.stem for p in ((root or factory_dir()) / "webhooks").glob("*.yaml"))


@dataclass
class FactorySpec:
    root: Path
    factory: dict[str, Any]
    workers: dict[str, Worker]
    errors: list[str] = field(default_factory=list)

    @property
    def blueprint(self) -> dict[str, Any]:
        return self.factory.get("blueprint") or {}

    @property
    def stages(self) -> dict[str, dict[str, Any]]:
        return self.blueprint.get("stages", {})

    @property
    def default_model(self) -> str | None:
        return (self.factory.get("workerDefaults") or {}).get("model")

    def worker_prompt(self, name: str) -> str:
        if name not in self.workers:
            raise FactorySpecError(f"worker {name!r} is not defined in factory/workers")
        return self.workers[name].prompt

    def stage_prompt(self, stage: str) -> str:
        p = self.stages[stage]["prompt"]
        return (self.root / p["file"]).read_text().strip() if isinstance(p, dict) else str(p)

    def edges(self) -> list[tuple[str, str, str]]:
        """(from, to, when) for every transition, including start and end."""
        return [(a, b, w) for a, b, w, _ in self._edges()]

    def _edges(self) -> list[tuple[str, str, str, str]]:
        out: list[tuple[str, str, str, str]] = []
        for src, spec in [("start", self.blueprint.get("start", {})), *self.stages.items()]:
            to = spec.get("to")
            if isinstance(to, str):
                out.append((src, to, "", ""))
            elif isinstance(to, list):
                out.extend((src, e["stage"], e["when"], (e.get("x-raf") or {}).get("label", "")) for e in to)
        return out

    def graph(self) -> dict[str, Any]:
        """What the web interface needs to draw the blueprint."""
        nodes = []
        for name, s in self.stages.items():
            x = s.get("x-raf", {})
            worker = self.workers.get(s["worker"])
            nodes.append({
                "id": name, "label": s.get("displayName") or name, "worker": s["worker"],
                "role": worker.role if worker else "custom", "description": worker.meta.get("description", "") if worker else "",
                "executor": x.get("executor", "agent"), "icon": x.get("icon", ""), "row": x.get("row", 0), "col": x.get("col", 0),
                "gates": [{"name": g, "prompt": v.get("prompt", "").strip(), "outputs": v.get("outputs", "")}
                          for g, v in (s.get("gates") or {}).items()],
                "outputs": s.get("outputs", ""),
            })
        return {"name": self.factory.get("name"), "schemaVersion": self.factory.get("schemaVersion"),
                "nodes": nodes, "edges": [{"from": a, "to": b, "when": w, "label": lb} for a, b, w, lb in self._edges()]}


# ------------------------------------------------------------------------------ parsing
def _frontmatter(path: Path) -> tuple[dict[str, Any], str]:
    text = path.read_text().replace("\r\n", "\n").replace("\r", "\n")
    if not text.startswith("---\n"):
        raise FactorySpecError(f"{path}: must start with a --- frontmatter fence")
    end = text.find("\n---\n", 4)
    if end < 0:
        if text.rstrip().endswith("\n---") and text.count("\n---") == 1:
            return yaml.safe_load(text[4:text.rstrip().rfind("\n---")]) or {}, ""
        raise FactorySpecError(f"{path}: missing closing --- fence")
    return yaml.safe_load(text[4:end]) or {}, text[end + 5:]


class _UniqueKeyLoader(yaml.SafeLoader):
    pass


def _no_dupes(loader: yaml.SafeLoader, node: yaml.MappingNode, deep: bool = False) -> dict:
    keys = [loader.construct_object(k, deep=deep) for k, _ in node.value]
    dupes = {k for k in keys if keys.count(k) > 1}
    if dupes:
        raise FactorySpecError(f"duplicate keys {sorted(dupes)}")
    return loader.construct_mapping(node, deep)


_UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _no_dupes)


@cache
def _registry() -> Registry:
    resources = []
    for f in SCHEMA_DIR.glob("*.schema.json"):
        contents = json.loads(f.read_text())
        contents = {"$id": SCHEMA_BASE + f.name, **contents}
        resources.append((SCHEMA_BASE + f.name, Resource.from_contents(contents, default_specification=DRAFT202012)))
    return Registry().with_resources(resources)


def _validator(schema: str) -> Draft202012Validator:
    reg = _registry()
    return Draft202012Validator(reg.contents(SCHEMA_BASE + schema), registry=reg)


def _schema_errors(doc: Any, schema: str, where: str) -> list[str]:
    return [f"{where}: {'/'.join(map(str, e.absolute_path)) or '(root)'}: {e.message}"
            for e in sorted(_validator(schema).iter_errors(doc), key=lambda e: list(e.absolute_path))]


# ------------------------------------------------------------------------------ load + validate
def load(root: Path | None = None) -> FactorySpec:
    root = root or factory_dir()
    try:
        factory = yaml.load((root / "factory.yaml").read_text(), Loader=_UniqueKeyLoader) or {}
    except FileNotFoundError as e:
        raise FactorySpecError(f"{root}/factory.yaml not found") from e
    workers: dict[str, Worker] = {}
    for wf in sorted((root / "workers").glob("*/worker.md")):
        meta, body = _frontmatter(wf)
        workers[wf.parent.name] = Worker(wf.parent.name, meta, body.strip())
    spec = FactorySpec(root=root, factory=factory, workers=workers)
    spec.errors = validate(spec)
    return spec


def validate(spec: FactorySpec) -> list[str]:
    errs = _schema_errors(spec.factory, "factory.schema.json", "factory.yaml")
    for w in spec.workers.values():
        errs += _schema_errors(w.meta, "worker.schema.json", f"workers/{w.name}/worker.md")
    webhooks = set()
    for wf in sorted((spec.root / "webhooks").glob("*.yaml")):
        webhooks.add(wf.stem)
        errs += _schema_errors(yaml.load(wf.read_text(), Loader=_UniqueKeyLoader) or {}, "webhook.schema.json",
                               f"webhooks/{wf.name}")
    for af in sorted((spec.root / "automations").glob("*/automation.md")):
        meta, body = _frontmatter(af)
        errs += _schema_errors(meta, "automation.schema.json", f"automations/{af.parent.name}/automation.md")
        if meta.get("worker") and meta["worker"] not in spec.workers:
            errs.append(f"automations/{af.parent.name}: worker {meta['worker']!r} does not exist")
        if meta.get("stage") and meta["stage"] not in spec.stages:
            errs.append(f"automations/{af.parent.name}: stage {meta['stage']!r} does not exist")
        for trig in meta.get("triggers") or []:
            hook = (trig.get("filter") or {}).get("webhook")
            if trig.get("provider") == "webhook" and hook and hook not in webhooks:
                errs.append(f"automations/{af.parent.name}: webhook {hook!r} is not defined in webhooks/")

    # SPEC §5.2 workers
    if not spec.workers:
        errs.append("at least one worker is required")
    foremen = [w.name for w in spec.workers.values() if w.role == "foreman"]
    if len(foremen) != 1:
        errs.append(f"exactly one worker must declare workerRole: foreman (found {foremen})")
    if spec.blueprint:
        for w in spec.workers.values():
            if "spawnableBy" in w.meta:
                errs.append(f"workers/{w.name}: spawnableBy is not allowed when a blueprint is defined")

    # SPEC §5.3 blueprint (single root scope)
    bp = spec.blueprint
    if bp:
        if foremen and bp.get("worker") != foremen[0]:
            errs.append("blueprint.worker must name the foreman worker")
        names = set(spec.stages)
        for name, s in spec.stages.items():
            if name in RESERVED or "/" in name:
                errs.append(f"stage name {name!r} is reserved or contains '/'")
            if s.get("worker") not in spec.workers:
                errs.append(f"stage {name}: worker {s.get('worker')!r} does not exist")
            p = s.get("prompt")
            if isinstance(p, dict):
                target = (spec.root / p["file"]).resolve()
                if spec.root.resolve() not in target.parents or not target.is_file():
                    errs.append(f"stage {name}: prompt file {p['file']!r} does not exist inside the factory")
        for a, b, _ in spec.edges():
            if a == "start" and b == "end":
                errs.append("start.to must not target end")
            elif b != "end" and b not in names:
                errs.append(f"edge {a} -> {b}: unknown stage")
        reach, todo = set(), ["start"]
        adj: dict[str, list[str]] = {}
        for a, b, _ in spec.edges():
            adj.setdefault(a, []).append(b)
        while todo:
            n = todo.pop()
            if n in reach:
                continue
            reach.add(n)
            todo.extend(adj.get(n, []))
        if "end" not in reach:
            errs.append("end is not reachable from start")
    return errs


# What the orchestrator and crew implement. The blueprint in factory.yaml must match it exactly,
# so the diagram people see is the process that runs.
RUNTIME_EDGES = {
    ("start", "intake"),
    ("intake", "diagnose"), ("intake", "handover"),
    ("diagnose", "test"), ("diagnose", "close"), ("diagnose", "handover"),
    ("test", "review"),
    ("review", "explain"), ("review", "diagnose"), ("review", "handover"),
    ("explain", "apply"), ("explain", "diagnose"),
    ("apply", "verify"), ("apply", "handover"),
    ("verify", "transport"), ("verify", "diagnose"), ("verify", "handover"),
    ("transport", "close"), ("transport", "diagnose"),
    ("close", "end"), ("handover", "end"),
}
RUNTIME_STAGE_WORKERS = {"intake": "intake", "diagnose": "diagnosis", "test": "tester", "review": "reviewer",
                         "explain": "explainer"}


def check_against_runtime(spec: FactorySpec) -> list[str]:
    errs = []
    declared = {(a, b) for a, b, _ in spec.edges()}
    if missing := RUNTIME_EDGES - declared:
        errs.append(f"blueprint lacks transitions the runtime takes: {sorted(missing)}")
    if extra := declared - RUNTIME_EDGES:
        errs.append(f"blueprint declares transitions the runtime never takes: {sorted(extra)}")
    for stage, worker in RUNTIME_STAGE_WORKERS.items():
        if spec.stages.get(stage, {}).get("worker") != worker:
            errs.append(f"stage {stage} must be staffed by worker {worker}")
    gates = {n: list((s.get("gates") or {})) for n, s in spec.stages.items() if s.get("gates")}
    expected_gates = {"explain": ["approval"], "apply": ["sap_change"], "transport": ["release"]}
    if gates != expected_gates:
        errs.append(f"the runtime's gates are {expected_gates}, blueprint has {gates}")
    return errs


@cache
def current() -> FactorySpec:
    """The factory definition the runtime uses. Raises if it is invalid or does not match the runtime."""
    spec = load()
    problems = spec.errors + check_against_runtime(spec)
    if problems:
        raise FactorySpecError("factory definition is invalid:\n  " + "\n  ".join(problems))
    return spec
