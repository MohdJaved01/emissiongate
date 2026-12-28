# ADR-0055: Known weaknesses are looked for each week, and an exception ends

- Status: accepted (2026-12-28, by the maintainer)
- Date: 2026-12-28
- Builds on ADR-0027 (locked dependencies), ADR-0028 (the image) and ADR-0035 (releases)
- Changes no invariant

## Context

Nothing told us when something we ship became vulnerable. The first scan found no problem in the Python packages or in the history, and three
high ones in the image, in Go libraries built into OpenTofu. We already had its newest release, so there was nothing to update to. That is the normal
case for an image, and a scan that is always red is soon ignored.

## Decision

- **One workflow, `security.yml`,** for every pull request, for `main` and each week: CodeQL for our code and workflows, OSV-Scanner for the locked Python packages,
  Gitleaks for every commit, Grype for the published image, and the OpenSSF Scorecard. Ruff has Bandit's rules on, so no other tool is needed for them.
- **The scanners are pinned,** the downloaded ones by SHA-256 and the actions by commit. They get no secret, and their token can only read; CodeQL's can also write its findings. None runs in a job that signs or
  publishes, so the `image` workflow builds, inspects and pushes in separate jobs, and pushes only what has the hash that the build gave it.
- **OSV-Scanner, Gitleaks and Grype first have to find something planted.** A report on the image that is empty, or that did not recognise Debian, is an error and not a pass.
- **The scanners get their settings by name.** Each of them also obeys files that it finds in what it scans, such as `.gitleaksignore`, and those have no last day. We tried it: one such file in a pull request
  turned the check green. Now they have no effect, and a test refuses them.
- **In the image, a high or critical vulnerability that has a fix fails** before the image is pushed and each week after. One that nobody has fixed is only listed.
- **An exception names one vulnerability in one package, a reason and a last day.** `contained` (it cannot do harm where the image runs) lasts at most 90 days. `fix` (it can) lasts at most as long as
  SECURITY.md promises for a fix: 7 days for a critical one, 30 for a high one. After that the scan fails again. An unclear exception is an error, not an exception, and so is one that starts after today. For Python packages,
  OSV-Scanner reads its own kind of file, `.github/accepted-python-vulnerabilities.toml`; a test holds each entry to a reason and at most 90 days.
- **The published image is not scanned on pull requests.** A vulnerability that was published last night would stop all of them, also the one that fixes it.
- **What reads a pull request is fuzzed** with Hypothesis: the screen, the plan reader and the comment. The examples are the same in every CI run, so a pull request does not fail by chance; the weekly run
  looks for new ones.
- **Tools that Dependabot cannot see** get one issue when a newer version is out. A person updates version and hash.

## Consequences

- A person has to look at each exception again when it ends. That is what it is for.
- Medium and low vulnerabilities are counted and not judged. One that has a fix and no severity yet is listed by name and does not fail; it is judged once it has a severity.
- A release needs a commit whose scans passed on `main`, not only its tests.
- CodeQL and the Scorecard give findings to GitHub. The Scorecard's result is not published at the OpenSSF; a badge would need that.
- Hypothesis (MPL-2.0) is a new development tool. It is not in the wheel or in the image. The Scorecard does not count it as fuzzing.

## Alternatives

- **Atheris** measures which code an input reaches, so it finds more in parsers. It needs a compiler or a wheel for each version of Python, and does not run on Windows. Possible later, with the
  same properties.
- **Grype's own list of exceptions** has no last day.
- **Trivy** does the same as Grype. We already use Syft, by the same makers, for the list of what is in the image.
