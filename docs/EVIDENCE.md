# Evidence of a run

What a run leaves behind, how to check it, how to keep it for years, and what personal data is in it. For whoever has to show later what the gate decided and why.
Needs EmissionGate 0.6.0 or later. Decisions: ADR-0052 to ADR-0054.

## What a run leaves

One directory, `runs/<run id>/`. In CI it is in the output `evidence-path`, and in the artefacts `emissiongate-gate-…` and `emissiongate-publish-…`.
**The one from publish is the one to keep**: it says who accepted, and has the evaluate run in `evaluation/`.

| File | What is in it |
|---|---|
| `evidence.json` | the hash of every other file, the ledger's last hash, the hashes of the plans and the telemetry, and the engine with its image digest. Written last |
| `ledger.sqlite`, `blobs/` | every step, in order. Each row holds the hash of the row before it |
| `inputs.json` | what the figures are made from: types, counts, hours, regions, loads, the policy, and the prices that were used. Never the plan |
| `gate_result.json` | the result: figures, status, who accepted, how and why |
| `comment.md` | the comment on the pull request |
| `evaluation.json`, `prediction.json` | from evaluate: what publish decided on, and what [`calibrate`](GATE.md#7-calibration-loop--predict-on-the-pr-verify-after-deploy) reads |

`calibrate`, `reconcile` and the sweep leave an `evidence.json` too. A run that was refused has one as well, without a result. If the evaluate run's own record does not fit itself, `evaluation/` has only
`evaluation.json`, and the ledger says why.

## Check it

```bash
emissiongate evidence verify runs/<run id>    # every file, and the ledger
emissiongate ledger verify runs/<run id>      # the ledger alone
emissiongate gate --replay runs/<run id>      # make the result again and compare it
```

All three exit with 0 if everything is in order, 1 if something was changed or differs, and 2 if there is nothing they can read. A 2 is never a pass.
In a run of the gate, an added file is found too. The directory of a sweep, `calibrate` or `reconcile` can hold other files of yours, so there it is not.

`--replay` computes every figure, the status and the comment again from `inputs.json`, and they must be exactly the same. It also judges
again, by the policy of the run, whether whoever accepted was allowed to. It needs the same factors and a methodology that agrees for the gate, as 1.1 and 1.2 do. If yours
differ, it says which image to use:

```bash
docker run --rm --network none --user "$(id -u):$(id -g)" -v "$PWD/runs:/runs:ro" <image from the message> gate --replay /runs/<run id>
```

**What this cannot show.** Someone who can rewrite the whole directory can also rewrite all its hashes. Only a signature, or a copy they cannot reach, shows that. So sign it and
store it elsewhere.

## Sign it and keep it

Artefacts are not a record: GitHub deletes them after at most 90 days in a public repository, and 400 in a private one. The Action's input `retention-days` sets how long.

[`emissiongate-evidence.yml`](../examples/workflows/emissiongate-evidence.yml) runs after every publish, also when the check failed. It

1. downloads what publish left,
2. checks it, and with `pseudonym-key` makes [the copy without names](#personal-data) (`command: evidence`; no token, no network),
3. signs `evidence.json` with GitHub's artifact attestations,
4. stores everything, with the signature, in an S3 bucket with Object Lock.

> **Not yet tried on a real bucket.** The checks and the copy are tested. Steps 3 and 4 use the actions and commands of GitHub and AWS as documented. Try them in a test account first.

The bucket and the role are yours to make:

- **Bucket**: versioning and [Object Lock](https://docs.aws.amazon.com/AmazonS3/latest/userguide/object-lock.html) on, with a default retention in *compliance* mode for as long
  as your auditor asks. In compliance mode nobody can delete an object before then, the account's root user included, so start with one day.
- **Role**: trusts GitHub's OIDC provider for `repo:<owner>/<repository>:ref:refs/heads/<default branch>` only, and may only `s3:PutObject` below `<bucket>/<owner>/<repository>/`.
- **Repository**: the variables `EMISSIONGATE_EVIDENCE_ROLE`, `EMISSIONGATE_EVIDENCE_REGION` and `EMISSIONGATE_EVIDENCE_BUCKET`, and the secret `EMISSIONGATE_PSEUDONYM_KEY`.

To check a stored run years later:

```bash
gh attestation verify <run id>/evidence.json --repo <owner>/<repository> --bundle <run id>.sigstore.json \
  --signer-workflow <owner>/<repository>/.github/workflows/emissiongate-evidence.yml
emissiongate evidence verify <run id>
```

**A signature with your own key.** GitHub's attestations work in public repositories, and in private ones with GitHub Enterprise Cloud. In a public repository the signature
is also in Sigstore's public log, with the repository's name and the hash. If neither suits you, sign the SHA-256 of `evidence.json` with a key in your own key service, such as
[AWS KMS](https://docs.aws.amazon.com/kms/latest/APIReference/API_Sign.html), in place of step 3, and store the signature beside it. `evidence verify` prints that hash.

**Other stores.** Only the last step changes. Azure has [immutable storage](https://learn.microsoft.com/azure/storage/blobs/immutable-storage-overview) for blobs, and Google Cloud has
[Bucket Lock](https://cloud.google.com/storage/docs/bucket-lock). Neither has been tried.

## Send it to a log system

```bash
emissiongate evidence export runs/* --out emissiongate.jsonl
```

One JSON object per line. First the run (`"type": "emissiongate.run"`), then each event of its ledger (`"type": "emissiongate.event"`). Every line has the repository and the pull request.
Useful searches:

| Question | Search |
|---|---|
| Who used [break-glass](CONFIGURATION.md#who-may-accept)? | `accepted_how` is `break_glass` |
| Which increases were accepted? | `status` is `accepted` |
| What went wrong or was refused, and why? | `kind` is `error` or `fallback`; the reason is in `detail` |

`--format otlp` writes OpenTelemetry spans instead, without names. The first line of a run has its `metrics`. What to watch, and logs while a run goes on: [OPERATIONS.md](OPERATIONS.md#logs).

`export` does not check anything. Run `evidence verify` first if that matters.

## Personal data

| What | Where | Why |
|---|---|---|
| the login of whoever accepted an increase | result, comment, ledger | to say who decided |
| the logins of people whose acceptance did not count | comment, ledger | to say why it did not |
| the reason they wrote | result, comment, ledger | a reason is required |
| in a sweep: the login, on the computer, of whoever started it | ledger, manifest, report | to say who approved the scope |
| logins named in the policy; owners and reasons of suppressions | `inputs.json`, evaluation | the rules that applied |

All data, not only that of evidence: [PRIVACY.md](compliance/PRIVACY.md).

EmissionGate sends none of it anywhere but to the pull request. It is in your repository's artefacts and in your store. You decide how long to keep it, and you answer requests about it.

Do not put names into storage that nobody can delete from. Make a copy without them:

```bash
export EG_PSEUDONYM_KEY=…    # 32 characters or more, for example from: openssl rand -hex 32
emissiongate evidence pseudonymise runs/<run id> --out copy/<run id>
```

Each person becomes something like `person-3f9a…`, the same in every run made with that key. Reasons are removed and the comment is left out. The copy can be verified and replayed like the
original, and names its hash, but a replay cannot judge the removed reasons again, and says so.

If a known name is still a word in some other field, no copy is made. The names of resources, projects, teams and environments, tag values in the policy,
file paths, the image's address and the repository's name stay as they are, so do not put a person's name in a path. If only the evaluate run cannot be copied, the copy is made without it,
`evidence.json` says so in `without_evaluation`, and it cannot be replayed.

**It is pseudonymous, not anonymous.** The pull request's number is still there, and its page on GitHub says who accepted. Someone with the key can test a list of logins. Keep the key where few people can
read it, and destroy it when nobody should be able to link the runs to people any more.
