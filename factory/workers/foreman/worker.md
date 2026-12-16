---
description: Moves each ticket through the blueprint, runs the write path (apply, verify, transport) and the gates.
workerRole: foreman
x-raf:
  implementation: raf.orchestrator.engine.Orchestrator
  llm: false
---
The foreman of the Role & Auth Factory is deterministic code, not a language model. It polls the
ticket board, follows the blueprint in factory.yaml, dispatches each agent stage to its worker,
waits at the two human gates, and runs apply, verify and transport through raf-mcp. Code, not a
model, decides when a ticket moves forward.
