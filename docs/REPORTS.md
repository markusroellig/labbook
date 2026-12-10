# Reports in the notebook

Entries record experiments: a hypothesis committed before the run, numbers from the ledger, a verdict. Reports are
something else: a summary, a review, a design note or a handover written afterwards. They carry conclusions and
decisions that are hard to find again when they only live as files in the project. `lb.py report add` puts a frozen
copy of such a report into the notebook, so that it appears in the book next to the work it summarises.

```
python3 tools/lb.py report add reports/MORNING_REPORT.md --entries 2026-01-05_fit,2026-01-05_gate
python3 tools/lb.py report add reports/MORNING_REPORT.md --date 2026-01-07 --replaces 2026-01-05_morning-report
```

* The source file stays where it is and remains the working copy. The notebook copy is
  `reports/<date>_<slug>/report.qmd` with the title (first level-1 heading unless `--title`), the source path, the
  SHA-256 of the source at the time of the copy, the time it was added and the entries it is based on.
* The copy is frozen. Once committed it must not change; the check reports "Report modified". A newer version of the
  report is added as a new copy with `--replaces <report id>`; both stay in the book.
* In the book a report stands under its day (`--date`, default today) after the entries of that day, headed
  "Report: <title>" and marked as a report: it has no committed hypothesis and its numbers are typed by hand, so a
  sentence in a report does not carry the weight of an entry result. Every entry named with `--entries` shows the
  line "Summarised in report ...". The overview lists all reports.
* Reports are not rendered or linted by `lb.py check` and the Stop hook (they are not written under the entry rules);
  they are rendered with the book only.
* What belongs here: dated result and decision reports. What does not: generated status tables that change daily
  (link to them instead) and working material.
* Limits: only text files (`.md`, `.qmd`, `.txt`); relative image links of the source are not copied and will not
  show in the book (the command lists them).
