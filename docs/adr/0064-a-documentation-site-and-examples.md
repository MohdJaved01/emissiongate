# ADR-0064: A documentation site that loads nothing from elsewhere, and examples made from this repository

- Status: accepted (2026-12-29, by the maintainer, who approved the decisions of E10 in advance)
- Date: 2026-12-29
- Amends ADR-0009 (no server or dashboard) for documentation. It still holds for the product
- Changes no invariant

## Context

Version 1.0 needs documentation that somebody new can follow. GitHub shows our pages one by one, without search or order. ADR-0009 rules out a server and a dashboard, because they cost energy while nobody looks and show reports that
nobody acts on.

## Decision

- **A static site on GitHub Pages**, built from `docs/` by mkdocs with the Material theme. It holds documentation and no results, needs no server of ours, and is built only when the pages change.
- **It loads nothing from elsewhere**: no fonts, analytics, maps or buttons from other hosts. A Content-Security-Policy says so to the browser, and `scripts/check_site.py` reads every built page. Mermaid, for the
  diagrams, is fetched at build time by its hash and served by the site.
- **Pages stay readable on GitHub.** Links are written for GitHub, and a hook rewrites those that leave the site.
- **What can be wrong is checked.** `CONFIG_REFERENCE.md` is made from the schema, so each key has a description. The recipes of the cookbook are policies with cases, and tests run them. CI runs the quickstart's commands as
  the page has them.
- **Its tools are locked** in `.github/docs-requirements.txt`, apart from those of the product and its image.
- **Example repositories are made from `examples/repositories/`** by `scripts/build_example_repos.py`. It writes files. A maintainer publishes them after a release.

## Consequences

- The site shows `main`. The pages say which version something needs, where that matters.
- **The theme gets security fixes until 5 May 2027.** Its authors' successor, Zensical, reads the same `mkdocs.yml`. We have to move by then. The pages are plain Markdown and stay as they are.
- The example repositories have to be updated after each release ([RELEASING.md](../RELEASING.md)).

## Alternatives

- **Zensical now**: version 0.1 when this was written.
- **GitHub's wiki**: no review and no tests.
- **One example repository with four directories**: nobody could press *Use this template*, and one repository can only have one workflow with our name.
