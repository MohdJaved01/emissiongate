# Template: data protection assessment for EmissionGate

For your privacy team. Most organisations will find that a full assessment under Article 35 GDPR is not needed, because the risk is low; that is yours to decide, and this
page can record why. Text in *italics* is for you to replace. The facts are from [PRIVACY.md](PRIVACY.md), as of 28 December 2026.

## 1. What is planned

| | |
|---|---|
| Controller | *your organisation* |
| Responsible team, date | *…* |
| Version of EmissionGate, pinned commit | *…* |
| Repositories | *…* |
| Purpose | show the estimated emissions of changes to infrastructure, and record who accepted an increase |
| Lawful basis | *for example legitimate interests: orderly and traceable changes to infrastructure* |
| Works council, if you have one | *informed or agreed on …* |

## 2. Data, people, recipients

| Data | People | Where | Kept for | Who can read it |
|---|---|---|---|---|
| login of who accepted, or tried to | engineers with write access | comment, logs and summaries of runs, artefacts, archive | *…* | *everyone who can read the repository* |
| their reason | the same, and anybody named in it | the same | *…* | *…* |
| login of who starts a sweep, *if you use it* | *…* | ledger and report on that machine | *…* | *…* |
| logins in the policy and in suppressions | approvers, owners | configuration, artefacts, archive | *…* | *…* |
| *names in resource names, tags or paths, if any* | *…* | the same | *…* | *…* |

Recipients: GitHub, as your processor. *Your archive's provider.* The project gets nothing. Transfers to other countries: *as in your contracts with these two*.

## 3. Is it necessary and proportionate?

- A login is needed to show that somebody who was allowed to accepted the increase. A reason is required so that others can follow it.
- Nothing is collected about how fast, how often or how well somebody works. *We will not use the records to assess people.*
- The archive holds copies without names: *yes / no, because …*

## 4. Risks

| Risk | How likely, how bad (*yours to judge*) | What reduces it | Left |
|---|---|---|---|
| Records are used to compare or rate people | *…* | a purpose in writing; copies without names; a short retention | *…* |
| Someone writes personal or confidential things into a reason | *…* | guidance to the team; the comment can be edited, the artefact deleted | *…* |
| Names are in storage that nobody can delete from | *…* | `evidence pseudonymise` before storing | *…* |
| The repository, and so the records, can be read by more people than intended | *…* | rights in GitHub; private repositories | *…* |
| A plan with secrets reaches an artefact | *…* | EmissionGate keeps only hashes and needed attributes; your own pipeline must not upload the plan | *…* |

## 5. Decision

| | |
|---|---|
| Full assessment under Article 35 needed? | *no, because … / yes* |
| Views of the data protection officer | *…* |
| Decision, name, date | *…* |
| Look at it again | *when EmissionGate gets a new major version, or on …* |
