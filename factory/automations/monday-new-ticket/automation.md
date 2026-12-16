---
displayName: New ticket on the monday.com board
triggers:
  - provider: monday
    event: item_status_changed
    filter:
      column: status
      value: New
x-raf:
  delivery: polling   # the orchestrator polls the board every 30 seconds; webhooks can replace it later
---
A new SAP authorization ticket arrived on the board. Work it through the blueprint from the intake stage.
