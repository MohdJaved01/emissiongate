"""Default IANA time zone per AWS region, used for schedule recurrences (INTERVENTIONS `schedule`).

Configuration, not a coefficient: it only decides the `time_zone` written into a schedule.
"""

from __future__ import annotations

REGION_TIME_ZONES: dict[str, str] = {
    "us-east-1": "America/New_York",
    "us-east-2": "America/New_York",
    "us-west-1": "America/Los_Angeles",
    "us-west-2": "America/Los_Angeles",
    "ca-central-1": "America/Toronto",
    "eu-west-1": "Europe/Dublin",
    "eu-west-2": "Europe/London",
    "eu-west-3": "Europe/Paris",
    "eu-central-1": "Europe/Berlin",
    "eu-north-1": "Europe/Stockholm",
    "ap-south-1": "Asia/Kolkata",
    "ap-southeast-1": "Asia/Singapore",
    "ap-northeast-1": "Asia/Tokyo",
    "us-gov-east-1": "America/New_York",
    "us-gov-west-1": "America/Los_Angeles",
    "ca-west-1": "America/Edmonton",
    "mx-central-1": "America/Mexico_City",
    "sa-east-1": "America/Sao_Paulo",
    "eu-central-2": "Europe/Zurich",
    "eu-south-1": "Europe/Rome",
    "eu-south-2": "Europe/Madrid",
    "af-south-1": "Africa/Johannesburg",
    "il-central-1": "Asia/Jerusalem",
    "me-central-1": "Asia/Dubai",
    "me-south-1": "Asia/Bahrain",
    "ap-south-2": "Asia/Kolkata",
    "ap-southeast-2": "Australia/Sydney",
    "ap-southeast-3": "Asia/Jakarta",
    "ap-southeast-4": "Australia/Melbourne",
    "ap-southeast-5": "Asia/Kuala_Lumpur",
    "ap-southeast-6": "Pacific/Auckland",
    "ap-southeast-7": "Asia/Bangkok",
    "ap-east-1": "Asia/Hong_Kong",
    "ap-east-2": "Asia/Taipei",
    "ap-northeast-2": "Asia/Seoul",
    "ap-northeast-3": "Asia/Tokyo",
    "cn-north-1": "Asia/Shanghai",
    "cn-northwest-1": "Asia/Shanghai",
}


def region_time_zone(region: str) -> str:
    try:
        return REGION_TIME_ZONES[region]
    except KeyError as exc:
        raise KeyError(f"no default time zone for region {region!r}") from exc


def provider_alias(region: str) -> str:
    return region.replace("-", "_")
