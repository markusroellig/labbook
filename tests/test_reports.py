"""Reports: frozen copies of report files in the notebook (lb.py report add), shown in the book under their day."""
import hashlib
import re

from conftest import write_hypothesis


def add_report(project, name="STATUS_REPORT.md", text="# Status of the fit\n\nThe ratio is 2.0.\n\n## Detail\n\nmore\n",
               *args, check=True):
    src = project.root / "reports" / name
    src.parent.mkdir(exist_ok=True)
    src.write_text(text)
    return src, project.lb("report", "add", f"reports/{name}", *args, check=check)


def test_report_add_copies_the_text_and_records_source_and_hash(project):
    src, r = add_report(project, "STATUS_REPORT.md", "# Status of the fit\n\nThe ratio is 2.0.\n", "--date", "2026-01-05")
    rep = project.root / r.stdout.strip()
    assert rep == project.nb / "reports" / "2026-01-05_status-report" / "report.qmd"
    t = rep.read_text()
    assert 'title: "Status of the fit"' in t and "kind: report" in t and 'source: "reports/STATUS_REPORT.md"' in t
    assert f"source_sha256: {hashlib.sha256(src.read_bytes()).hexdigest()}" in t
    assert t.endswith("# Status of the fit\n\nThe ratio is 2.0.\n")
    assert src.exists()                                          # the working copy stays where it is
    assert project.lb("check", "--no-render", check=False).returncode == 0


def test_report_add_refuses_duplicates_unknown_entries_and_unknown_predecessors(project):
    add_report(project, "A.md", "# A\n", "--date", "2026-01-05")
    r = add_report(project, "A.md", "# A v2\n", "--date", "2026-01-05", check=False)[1]
    assert r.returncode == 1 and "already exists" in r.stderr
    r = add_report(project, "B.md", "# B\n", "--entries", "2026-01-01_missing", check=False)[1]
    assert r.returncode == 1 and "does not exist" in r.stderr
    r = add_report(project, "C.md", "# C\n", "--replaces", "2026-01-01_missing", check=False)[1]
    assert r.returncode == 1 and "does not exist" in r.stderr
    r = add_report(project, "A.md", "# A v2\n", "--date", "2026-01-06", "--replaces", "2026-01-05_a")[1]
    assert 'replaces: "2026-01-05_a"' in (project.root / r.stdout.strip()).read_text()


def test_committed_report_is_frozen(project):
    rep = project.root / add_report(project)[1].stdout.strip()
    project.commit("report")
    assert project.lb("check", "--no-render", check=False).returncode == 0
    rep.write_text(rep.read_text().replace("2.0", "3.0"))
    r = project.lb("check", "--no-render", check=False)
    assert r.returncode != 0 and "Report modified" in r.stdout and "--replaces" in r.stdout


def test_book_shows_the_report_under_its_day_and_links_it_from_the_entry(project):
    entry = project.root / project.lb("new", "fit", "--title", "Fit run").stdout.strip()
    write_hypothesis(entry)
    eid = entry.parent.name
    add_report(project, "STATUS_REPORT.md", "# Status of the fit\n\nThe ratio is 2.0.\n\n## Detail\n\nmore\n",
               "--entries", eid, "--date", eid[:10])
    project.lb("book", "--no-render")
    chapters = sorted((project.nb / "_generated" / "book").glob("*.qmd"))
    text = "\n".join(c.read_text() for c in chapters)
    assert "### Report: Status of the fit" in text
    assert "report (not an experiment entry" in text and f"based on `{eid}`" in text
    assert "#### Status of the fit" in text and "##### Detail" in text        # headings below the report heading
    assert re.search(r"### Fit run\n\n\*.*\*\n\n\*Summarised in report `" + eid[:10] + r"_status-report`", text)
    assert text.index("### Fit run") < text.index("### Report: Status of the fit")   # entries first, then reports
    assert "## Reports" in (project.nb / "_generated" / "overview.md").read_text()


def test_report_in_a_legacy_notebook_goes_to_berichte(tmp_path):
    from conftest import make_project
    p = make_project(tmp_path)
    (p.nb / "_templates").rename(p.nb / "_vorlagen")
    (p.root / "R.md").write_text("# R\n")
    r = p.lb("report", "add", "R.md", check=False)
    assert r.returncode == 0 and "/berichte/" in r.stdout
