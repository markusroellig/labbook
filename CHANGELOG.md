# Changelog

## Unreleased

### Added
- Reports as a third document kind: `lb.py report add FILE [--title T] [--slug S] [--date D] [--entries IDS]
  [--replaces ID]` stores a frozen copy of a report (`.md`, `.qmd`, `.txt`) in `reports/<date>_<slug>/report.qmd`
  (`berichte/` in a legacy notebook) with its source path, SHA-256 and the entries it is based on. The file in the
  project stays the working copy. The book shows the report under its day after the entries, marked as a report
  (no committed hypothesis, numbers typed by hand), and each named entry gets a line "Summarised in report ...";
  the overview lists the reports. A committed report must not change (check failure "Report modified"); a later
  version is added with `--replaces`. Reports are not rendered or linted by the check. Relative image links of the
  source are not copied (the command says so). See docs/REPORTS.md.
- Errata ledger (`errata.tsv`, protected and append-only) and `lb.py erratum add|confirm|withdraw`: a statement
  in a closed entry that later turns out to be wrong is recorded without editing the entry, and the correction is
  shown wherever the original is read — a warning box in the book, a notice attached by the PostToolUse hook when
  an agent reads `entry.qmd` (Read tool or shell), a check failure when an open entry cites a result of an entry
  with errata without naming the erratum, and a check failure when a closed correction entry (`corrected: X`) has
  no erratum on X. `confirm`/`withdraw` are blocked for agents (maintainer only). See docs/ERRATA.md.
- Abbreviation rule: every entry, summary and audit defines the run names, tags and labels it uses in
  a section "Abbreviations" (conventions, skill, and the entry, summary and audit templates). Existing
  documents are not affected; the checker does not require the section.
- Two entry lint rules (errors in `lb.py check` and the Stop hook, applied to `entry.qmd`): (1) a Markdown image
  `![..](fig/<name>.pdf|png|svg|jpg)` with an explicit extension (write `fig/<name>` so Quarto picks png for HTML,
  pdf for PDF; opt out per line with `<!-- lint: allow-extension -->`); (2) the TeX font switches `\rm \bf \it \sl
  \sc \tt` in inline/display math and raw LaTeX blocks (undefined in xelatex/scrartcl with unicode-math; use
  `\mathrm{}`, `\mathbf{}`, `\mathit{}`). Code blocks, inline code and HTML comments are ignored.
- `lb.py check --since DATE` / `[check] lint_since = "YYYY-MM-DD"`: apply these two rules only to entries whose id
  starts with a date >= DATE, so closed (immutable) entries can be grandfathered.
- `lb.py commit [ENTRY_OR_PATH …] -F MSGFILE [--ledger] [--no-push] [--dry-run]`: commits exactly the named
  entries or notebook paths through a private index (write-tree/commit-tree/update-ref) under a machine-wide
  lock, then fast-forwards to origin and pushes. Several agents in one notebook clone no longer sweep each
  other's staged files into their commits (index race seen 2026-10-20).
- `[trace] rotate_mb` (default 50): a session trace above this size continues in `<stem>_p2.jsonl`,
  `_p3.jsonl` …; the mapping is advanced once under the state lock even with concurrent hook processes.
  A 107 MB trace had exceeded GitHub's 100 MB file limit and blocked every push (2026-10-20).

### Changed
- Render cache: the Stop hook keys re-rendering on a content hash (document text, referenced figures and
  data files, cited ledger rows and provenance, shortcode filter, `_quarto.yml`, format, Quarto version)
  instead of the mtime of `entry.qmd`. Pulls, checkouts and frontmatter edits without a content change no
  longer trigger xelatex; a changed figure now does; a missing output file forces a render.

### Fixed
- Shortcode `result`: the ledger was read and split once per shortcode, so the render time grew with ledger size
  times shortcode count (a book with 31 000 result shortcodes on a 72 000-line ledger: hours). It is now read once per
  pandoc process; one entry with 715 shortcodes renders in 9 s instead of 6.5 min, output byte-identical. The
  shortcode file is part of the render key: after the upgrade the maintainer refreshes the protection manifest and
  runs `lb.py check --no-render` once, otherwise the next check re-renders every document.
- `lb.py result --value -7e-05`: negative values in exponent notation were taken for an option by
  argparse's narrow negative-number matcher; the `result` subparser now accepts them (`--value=X` keeps
  working).

## 0.2.0 – 2026-09-25

First release prepared for use outside the project it came from.

### Changed
- English names are canonical everywhere a user touches the framework: CLI subcommands and options,
  configuration sections and keys (`[paths] notebook`, `[protection] protected`, `[check] render = "off"`,
  ...), shortcodes (`result`, `run-param`), notebook layout (`entries/`, `_templates/`, `summary.qmd`,
  `conventions.qmd`, `_book/`), the skill (`labbook`), the audit agent (`labbook-auditor`),
  `CLAUDE.labbook.md`, `Makefile.labbook`, `.claude/labbook.toml`. The run marker printed by
  `lb.py run` is `RUN R-NNNN exit=N`.
- The German names of 0.1 keep working: configuration keys are mapped on load, `.claude/laborbuch.toml`
  is found, a notebook with `_vorlagen/` keeps its German layout, the German CLI names and shortcodes
  are aliases. Ledger formats (results.tsv, provenance.json, events.jsonl) are unchanged.
- Templates, conventions, skill and auditor are project-neutral.
- `install.sh`: `--notebook DIR`, `--upgrade`; merges the hooks into an existing
  `.claude/settings.json` (backup kept) instead of asking for a manual merge; adds the transcript
  archive to `.gitignore`; portable path rewriting (perl instead of GNU sed).
- The notebook `.gitignore` keeps rendered books, generated overviews, state and locks out of git.

### Fixed
- Protection bypass: a shell line that started with an `lb.py` call was exempt as a whole, so
  `python3 tools/lb.py check; rm labbook/results.tsv` passed. Every segment of a command line is now
  checked; the command run by `lb.py run -- ...` and redirections of `lb.py` output are checked too.
- `preflight` reported the Python version check as passed unconditionally.
- `tools/lb.py` could not import its library when run from the framework repository.

### Added
- Entry timestamps: `opened` (set by `lb.py new`, also when an older template lacks the field) and
  `closed` (set by the new `lb.py close <id> --verdict …`, which refuses and leaves the file unchanged
  if the entry would not pass the check). The checker requires a valid `closed` for closed entries
  that carry `opened`; older entries get both times from git history in the book.
- Book structure month › ISO week › day › entry: `lb.py book` generates one chapter per week
  (headings of the included documents shifted, relative paths rewritten); `--no-render` writes only
  the sources. The overview table shows opened/closed.
- Per-machine run-ID ranges (`[run] id_range`, env `LB_ID_RANGE`) for notebooks shared by several machines.
- Bytecode (`__pycache__`) excluded from the protection manifest (differs between Python versions).
- Test suite (`tests/`, pytest) and GitHub Actions workflow; end-to-end demo `examples/demo/run_demo.sh`
  (a session with plan and summary, two entries – one confirmed, one refuted – five runs, an analysis
  with figure and metrics, both books).
- Screenshots in `docs/img/` and the demo book as `docs/example/labbook-demo.pdf`, shown in the README.
- `docs/REFERENCE.md`: CLI, configuration, file formats, compatibility names.

## 0.1.0 – 2026-09-22

First version, with German names, written for use in a single project.
