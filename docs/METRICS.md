# Measured loads

A figure needs to know how busy a machine is. The [gate](USING_THE_GATE.md) assumes a load if it has no measured one, and shows a range. The [sweep](SWEEP.md) never assumes one: without a file for a resource it gives no figure.

Both read the same files. EmissionGate has no access to your cloud and asks for none. It writes the queries, you run them with your own role, and it makes the files from the answers.

## From CloudWatch

**1. Write the queries**, from a plan of the default branch that was made against real state ([how](PLAN_JSON.md)). The plan has secrets in plain text, so keep it outside the repository.

```bash
emissiongate metrics queries --plan-json plan.json --out queries/
```

If the repository has several projects, do this for each, with the project's name as the gate's comment shows it: `--project envs/prod`.

**2. Run them.** There is one file for each region and 500 queries. The role needs only `cloudwatch:GetMetricData`.

```bash
for request in queries/requests/*.json; do
  name="$(basename "$request")"
  region="${name%-*}"
  aws cloudwatch get-metric-data --region "$region" --cli-input-json "file://$request" > "queries/answers/$name"
done
```

CloudWatch charges for `GetMetricData` by the number of metrics.

**3. Make the files.**

```bash
emissiongate metrics import --cloudwatch queries/ --data-dir ~/eg-data --data-origin customer
```

It writes `~/eg-data/metrics/`, and says which resources it left out and why. Give `~/eg-data` as `telemetry` to `evaluate`, or as `EG_DATA_DIR` to the sweep.

What it asks for:

| Resource | Load | How many ran | You have to |
|---|---|---|---|
| Auto Scaling group | `CPUUtilization` of the group | `GroupInServiceInstances` | switch on the group's metrics: `enabled_metrics = ["GroupInServiceInstances"]` in the code. AWS does not charge for them |
| Instance, database | `CPUUtilization` | hours with data. A machine that is off sends none | — |
| The same with a GPU | also `nvidia_smi_utilization_gpu` of the CloudWatch agent | as above | let the [agent](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/CloudWatch-Agent-NVIDIA-GPU.html) aggregate on `AutoScalingGroupName` or `InstanceId`. Or take the load from Prometheus |
| Bucket | — | what it stores in each class (`BucketSizeBytes`), without S3's own overhead | — |

There are no queries yet for other kinds, for example caches and search domains.

## From Prometheus

Give the loads to `import` as the answer to a range query. Each series needs the labels `address`, the resource's address in the plan, and `series`:

| `series` | Value |
|---|---|
| `cpu`, `gpu` | the mean load of the last hour, from 0 to 1 |
| `running` | how many instances ran, as the mean of the last hour |
| `requests` | requests in the last hour, optional |

With several projects also `project`. Recording rules are one way to get these labels, here with the node exporter and NVIDIA's DCGM exporter:

```yaml
groups:
  - name: emissiongate
    interval: 5m
    rules:
      - record: emissiongate:load
        expr: 1 - avg(rate(node_cpu_seconds_total{mode="idle", job="inference"}[1h]))
        labels: {address: aws_autoscaling_group.inference, series: cpu}
      - record: emissiongate:load
        expr: avg(avg_over_time(DCGM_FI_DEV_GPU_UTIL{job="inference"}[1h])) / 100
        labels: {address: aws_autoscaling_group.inference, series: gpu}
      - record: emissiongate:load
        expr: avg_over_time((count(count by (instance) (node_cpu_seconds_total{job="inference"})) or vector(0))[1h:1m])
        labels: {address: aws_autoscaling_group.inference, series: running}
```

The last rule counts machines, by the node exporter. If you count `up` instead, a machine with two exporters counts twice. `or vector(0)` matters: without it an hour in which none ran has no value. But a machine whose exporter is down looks as if it did not run, and so does everything while Prometheus is down: leave such days out of the time you ask for. If a series says that none ever ran, the import leaves the resource out, because a wrong label looks the same.

Ask with a step of one hour, from a full hour:

```bash
curl -fsG http://prometheus:9090/api/v1/query_range --data-urlencode query=emissiongate:load \
  -d start=2026-11-20T00:00:00Z -d end=2026-12-25T00:00:00Z -d step=3600 > loads.json
emissiongate metrics import --prometheus loads.json --data-dir ~/eg-data --data-origin customer
```

`--cloudwatch` and `--prometheus` work together, for example with the GPU from one and the rest from the other. If both have the same series of a resource, the import stops.

## What is not guessed

- If it is not known how many instances ran in an hour, the file begins after that hour.
- An hour whose load is not known is `null`. For a type with a GPU that needs both loads.
- An answer that is not complete, or a load above 100%, stops the import, and no file is written.

- If a group's metrics have the load of only some of its instances, the hour is unknown.

The number of a group is its mean of the hour, so it can be 0.4. Hours in which none ran count too. For a single machine the hour in which it was started or stopped counts in full, and its hours begin when it first sent something.

**After a change of size** the loads of the weeks before are of the old size. So the sweep opens no further fix for a resource if a part of its loads is from before its last one was merged. With 35 days of loads that is 35 days. It does not know when a merged fix was applied, nor of a change that somebody made without it: if a load looks too low for the new type, wait.

## The files

You can also write them yourself: one for each resource, `metrics/<address>.json`.

```json
{
  "synthetic": false,
  "resource_id": "module.app[\"eu\"].aws_autoscaling_group.web",
  "start": "2026-11-20T00:00:00Z",
  "interval_hours": 1,
  "running": [4, 4, 3],
  "cpu": [0.42, 0.38, null]
}
```

**The name** is the address with `%` and two digits for everything but letters, digits, `_`, `.` and `-`, for example `module.app%5B%22eu%22%5D.aws_autoscaling_group.web.json`. If the repository has several projects, the project's name and `~` come
first: `envs%2Fprod~aws_instance.web.json`. If all instances of a `count` or `for_each` are alike, they are one resource without its key, and one file. If they differ, each has its own.

In the top directory of the only project, the name in the code is enough, with `-` for `_`: `web-app.json` for `aws_autoscaling_group.web_app`. If two resources have that name, the sweep does not use it.

| Key | Meaning |
|---|---|
| `synthetic` | `false` for real measurements. It has to agree with `data-origin` |
| `resource_id` | the address. Needed if the file is named by it, because some file systems do not tell `Web` from `web`. Otherwise optional |
| `project` | the project's name, if the file is named with it |
| `start` | the first hour, with a time zone |
| `running` | how many instances ran in each hour, as a mean: 0.5 is one for half an hour. Count a Multi-AZ database once |
| `cpu` | their average load in each hour, from 0 to 1. `null` if it is not known |
| `gpu` | the same for GPUs. Needed if the type has one |
| `requests` | optional: requests in each hour, to tell working hours from idle ones |
| `stored_gb` | only for the sweep: what a bucket stores in each class, for example `{"STANDARD": 40000}` |
| `unattached_days` | only for the sweep: for how many days a volume has not been attached. CloudWatch does not say it |
| `as_of` | when you read these two, for example `"2026-11-20T00:00:00Z"`. Needed with them |

- All lists have the same length, one value for each hour. The last 35 days count, and at least 500 hours are needed.
- A file that does not fit, or ended more than 35 days ago, is not used. The gate's comment says so and assumes the load, and the sweep lists the resource without a figure.
- Keep the files where a pull request cannot change them, and outside the checkout.
