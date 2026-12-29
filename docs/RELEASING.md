# Making a release

For maintainers. Why it works this way: [ADR-0035](adr/0035-release-pipeline.md). How a user checks a release:
[SECURITY.md](../SECURITY.md#verifying-a-release).

1. **Version.** In a pull request, set the version in `pyproject.toml` and `src/emissiongate/__init__.py`, and
   write its section in `CHANGELOG.md`. Merge it.
2. **Image.** Run the `image` workflow on `main`:

   ```bash
   gh workflow run image.yml --ref main
   ```

   It builds, tests and scans the image for both architectures (if the scan stops it: [MAINTAINING.md](MAINTAINING.md#a-vulnerability-in-the-image)), pushes it by digest with its source code, SBOM and
   provenance, and signs it. Its summary shows two lines.
3. **Lock.** In a second pull request, put those two lines at the end of `image.lock`. Merge it. From this
   commit on, the Action uses the published image instead of building one, as long as nothing the image is
   built from changes.
4. **Tag.** When CI and the security scans have passed on that commit of `main`:

   ```bash
   git fetch && git tag v0.2.0 origin/main && git push origin v0.2.0
   ```

   The `release` workflow refuses the tag if the version, changelog, image and commit do not agree, if CI has
   not passed, or if the image is not public or not from the `image` workflow. Otherwise it publishes the release.
5. **Compatibility.** For a new minor version, add its folder to `tests/compat/`, as the text in `tests/compat/make.py` says ([ADR-0063](adr/0063-upgrades.md)).
6. **Examples.** In a third pull request, put the release's commit SHA and version in `examples/workflows/`, `examples/repositories/`, `LOCAL.md`,
   `PLAN_JSON.md` and `CONFIGURATION.md`, and the version in the commands of `README.md` and `QUICKSTART.md`. For a new minor version, add a row to the table in
   [COMPATIBILITY.md](COMPATIBILITY.md#upgrade).
7. **Example repositories.** When that is merged, [write them again](MAINTAINING.md#the-example-repositories).

If a step fails, fix it on `main` and start again from step 1 with the next version. A published release and its
tag cannot be changed. If only a draft was left behind, delete the draft.

## Once per repository

These need the owner, in a browser or with their own login:

- **The package must be public.** It was after the first run of `image`, on 23 Dec 2026. If it ever is not, the
  `release` workflow stops at its second check: the package's page → *Package settings* → *Change visibility*.
- **Immutable releases** are on since 23 Dec 2026 (*Settings → General → Releases*). A release's tag and files
  cannot be changed, and GitHub signs a statement about them.
- **PyPI (optional).** On pypi.org, add a trusted publisher for the project `emissiongate`: this repository,
  workflow `release.yml`, environment `pypi`. Create that environment in the repository with yourself as
  a required reviewer, then set the repository variable `PYPI` to `true`. No token is stored. Check first that the name is free.
- **Who may tag, and the other settings:** [MAINTAINING.md](MAINTAINING.md#settings-of-the-repository). The checks before a release run
  from the tag's own copy of the workflow, so whoever can push a tag on any commit can leave them out.
- **Marketplace (optional).** Edit the release and tick *Publish this Action to the GitHub Marketplace*.

## A security fix

Rebuild the image also when only Debian's packages have changed: `git` and the base get their fixes that way. The
base image's digest is updated by a pull request; `image` then gives a new digest for step 3.
