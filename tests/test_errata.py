"""Errata: a later correction must be visible wherever a closed entry is read (book, read hook, citation check),
without editing the closed entry."""
import re


def new_entry(project, slug, title="An entry"):
    return project.root / project.lb("new", slug, "--title", title).stdout.strip()


def close(project, entry, verdict="confirmed"):
    text = entry.read_text()
    fm_end = text.index("\n---", 4) + 4
    heads = re.findall(r"^## [^\n]+$", text[fm_end:], flags=re.M)
    entry.write_text(text[:fm_end] + "\n\n" + "\n\n".join(f"{h}\n\nnone" for h in heads) + "\n")
    project.commit(f"{entry.parent.name}: content")
    project.lb("close", entry.parent.name, "--verdict", verdict)
    project.commit(f"{entry.parent.name}: close")


def test_add_writes_ledger_and_read_hook_shows_notice(project):
    orig = new_entry(project, "carbon-shielding")
    close(project, orig)
    r = project.lb("erratum", "add", "--entry", orig.parent.name, "--statement", "amplified by lower n_e",
                   "--kind", "wrong", "--evidence", "sign of n_e effect reversed")
    assert re.search(r"ER-0*1 open", r.stdout)
    led = (project.nb / "errata.tsv").read_text().splitlines()
    assert led[0].startswith("time\terratum\tentry") and "amplified by lower n_e" in led[1]
    rel = f"{project.nb.name}/entries/{orig.parent.name}/entry.qmd"
    out = project.hook("post", {"hook_event_name": "PostToolUse", "tool_name": "Read",
                                "tool_input": {"file_path": str(project.root / rel)}, "tool_response": {}})
    assert "ERRATA for" in out.stdout and "amplified by lower n_e" in out.stdout
    out2 = project.hook("post", {"hook_event_name": "PostToolUse", "tool_name": "Bash",
                                 "tool_input": {"command": f"sed -n 1,40p {rel}"}, "tool_response": {}})
    assert "ERRATA for" in out2.stdout


def test_confirm_is_maintainer_only(project):
    r = project.hook("pre", {"hook_event_name": "PreToolUse", "tool_name": "Bash",
                             "tool_input": {"command": "python3 tools/lb.py erratum confirm ER-0001"}})
    assert r.returncode == 2 and "maintainer" in r.stderr


def test_correction_entry_needs_an_erratum(project):
    orig = new_entry(project, "mechanism")
    close(project, orig)
    corr = new_entry(project, "correction-mechanism")
    t = corr.read_text()
    corr.write_text(re.sub(r'^corrected:.*$', f'corrected: "{orig.parent.name}"', t, count=1, flags=re.M))
    project.commit("correction draft")
    close(project, corr)
    r = project.lb("check", "--all", "--no-render", check=False)
    assert "has no erratum" in r.stdout
    project.lb("erratum", "add", "--entry", orig.parent.name, "--statement", "x", "--kind", "wrong",
               "--correction", corr.parent.name, "--evidence", "review")
    r2 = project.lb("check", "--all", "--no-render", check=False)
    assert "has no erratum" not in r2.stdout


def test_book_shows_banner(project):
    orig = new_entry(project, "noise-floor")
    close(project, orig)
    project.lb("erratum", "add", "--entry", orig.parent.name, "--statement", "floor below 0.1 %",
               "--kind", "wrong", "--evidence", "ensemble ledger")
    project.lb("book", "--no-render")
    gen = "\n".join(p.read_text() for p in project.nb.rglob("*.qmd") if "_generated" in p.parts or "_generiert" in p.parts)
    assert "Errata — read before using this entry" in gen and "floor below 0.1 %" in gen


def test_confirmation_reason_does_not_replace_evidence(project):
    orig = new_entry(project, "aperture")
    close(project, orig)
    project.lb("erratum", "add", "--entry", orig.parent.name, "--statement", "aperture 8.98e-8 sr",
               "--kind", "wrong", "--evidence", "FITS header says 2.56e-8 sr")
    project.lb("erratum", "confirm", "ER-0001", "--reason", "checked")
    rel = f"{project.nb.name}/entries/{orig.parent.name}/entry.qmd"
    out = project.hook("post", {"hook_event_name": "PostToolUse", "tool_name": "Read",
                                "tool_input": {"file_path": str(project.root / rel)}, "tool_response": {}})
    assert "confirmed" in out.stdout and "FITS header says 2.56e-8 sr" in out.stdout and "checked" in out.stdout
