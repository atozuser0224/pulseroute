"""Agent core: normalized events, trigger collection, guards, and orchestration.

Architecture follows three proven patterns without adding new dependencies:

- Trigger -> condition -> action (Home Assistant): time/external triggers are
  collected into durable hook events, conditions are evaluated once when the
  event is claimed, and actions run through one pipeline.
- Intervention feedback (ProactiveAgent): rejected or ignored proposals are
  remembered and identical re-proposals are suppressed (Silence by Default).
- Durable execution (Temporal-like): hook events are claimed with a lease,
  retried with exponential backoff, and the automation loop runs behind a single
  leader lease so API workers and a dedicated worker never duplicate cycles.
"""
