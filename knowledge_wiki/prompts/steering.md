General corpus steering (applied on top of role prompts):
- Emphasize durable facts, named entities, metrics with basis/period, open
  questions, and CONFLICTS — not transient chatter.
- Prefer Korean or English matching the source language; do not translate
  unnecessarily.
- Document-specific clauses → document-scoped pages (`relations`/`metrics`/
  `open_questions` under that doc slug). Shared concepts → `entities/`.
- Escalations: only material risks, contradictions, or missing critical
  evidence.
- Identifiers first: names, IDs, paths, commands, versions, owners that a
  future agent can grep.
- When in doubt, leave an open question rather than inventing a fact.
