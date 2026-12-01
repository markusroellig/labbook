# Errata: making later corrections visible at the original

## Problem
Closed entries are immutable. When a statement in a closed entry later turns out to be wrong, the correction is
a new entry (`corrected: <old id>`). The link only runs from the correction back to the original: whoever opens
the original — a human in the book, an agent reading `entry.qmd`, or a later entry citing one of its results —
sees no hint. Wrong statements and numbers then travel on.

## Design
The original stays byte-identical. The correction is attached at every place the original is read:

| reader | mechanism |
|---|---|
| human, rendered book | a warning box "Errata — read before using this entry" at the top of the entry, generated at render time from the ledger |
| agent, Read tool or shell (`cat`, `sed`, `grep` naming `entries/<id>/entry.qmd`) | the PostToolUse hook attaches the errata notice to the tool result |
| later entry citing a result | `lb.py check` fails for an open document that cites a run of an entry with errata unless the text mentions the erratum id |
| correction workflow | `lb.py check` fails for a closed entry with `corrected: X` unless an erratum on X names it as the correction |

## Ledger
`<notebook>/errata.tsv`, protected and append-only (like `results.tsv`). Columns:
`time, erratum (ER-NNNN), entry, statement (quoted), kind (wrong|overstated|unsupported|superseded),
correction (entry id or report path), evidence, status (open|confirmed|withdrawn), by`.
A status change is a new row with the same id; the current state is the first row updated by later non-empty
fields.

## Commands
* `lb.py erratum add --entry ID --statement "..." --kind wrong --correction ID --evidence "..."` — anyone,
  status `open`.
* `lb.py erratum confirm ER-NNNN --reason "..."`, `lb.py erratum withdraw ER-NNNN --reason "..."` — maintainer
  only; the PreToolUse hook blocks them for agents. Open errata are shown as such ("open") until confirmed.

## Scope
Errata are for statements that are wrong, overstated, unsupported, or superseded by a later result. "We would do
it differently now" belongs in a new entry, not in the ledger.
