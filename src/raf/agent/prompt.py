"""Worker prompts come from the factory definition (factory/workers/<name>/worker.md)."""

from __future__ import annotations

from raf import factory_spec


def worker_prompt(worker: str) -> str:
    return factory_spec.current().worker_prompt(worker)


def diagnosis_prompt() -> str:
    return worker_prompt("diagnosis")
