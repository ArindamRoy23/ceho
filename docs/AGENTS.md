# Product manual

`docs/contributions.md` is the policy for this folder. Issues hold acceptance criteria. Do not copy those into the manual.

## Where a change is written

- Hot-server implementation detail goes in `technical/architecture/low-level-design.md` only. Do not add new architecture pages for slices of that design (schema notes, process foundation, outbox shape, and similar). Update the LLD instead.
- Split a topic out of the LLD only when the team explicitly asks for a later split.
- Delibero implementation detail goes in `delibero/low-level-design.md`. Do not add Delibero tables, processes, or package layout to the hot-server LLD. A one-line pointer from the hot LLD is enough.
- `technical/architecture/local-development.md` is a running memory and scratch pad. It is never committed. Make all implementation updates in the LLD.
- `technical/architecture/high-level-design.md` and `delibero/high-level-design.md` hold product-level shape, not table-level or process-level or implementation detail.
- `functional/` holds observable product behavior only, once it exists.

A pull request leaves this manual accurate for the change it makes. The issue body stays the pull request description.
