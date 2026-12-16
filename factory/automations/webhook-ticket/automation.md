---
displayName: Ticket from a webhook (generic, monday.com, Linear)
stage: intake
triggers:
  - provider: webhook
    event: received
    filter:
      webhook: generic
  - provider: webhook
    event: received
    filter:
      webhook: monday
  - provider: webhook
    event: received
    filter:
      webhook: linear
---
A ticket arrived through a webhook. Start it at the intake stage like any other ticket.
