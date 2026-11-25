"""Small helpers for reading and validating list-endpoint query parameters."""
import uuid
from datetime import datetime, time

from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from rest_framework.exceptions import ValidationError


def parse_dt(params, name, end_of_day=False):
    """Accepts 2026-11-01 or 2026-11-01T10:00:00Z. Returns aware datetime or None."""
    raw = params.get(name)
    if not raw:
        return None
    error = ValidationError({name: ["Use ISO format: YYYY-MM-DD or YYYY-MM-DDTHH:MM:SSZ."]})
    try:
        # Check for a plain date FIRST. On Django 5.x parse_datetime("2026-11-24")
        # also succeeds (returning midnight), which would make end_date exclude
        # the whole day instead of including it.
        d = parse_date(raw)
        if d is not None:
            value = datetime.combine(d, time.max if end_of_day else time.min)
        else:
            value = parse_datetime(raw)
    except ValueError:  # well-formed but impossible, e.g. 2026-13-45
        raise error
    if value is None:
        raise error
    if timezone.is_naive(value):
        value = timezone.make_aware(value)
    return value


def parse_uuid(params, name):
    raw = params.get(name)
    if not raw:
        return None
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise ValidationError({name: ["Must be a valid UUID."]})


def parse_csv(params, name, allowed=None):
    raw = params.get(name)
    if not raw:
        return None
    values = [v.strip() for v in raw.split(",") if v.strip()]
    if allowed is not None:
        bad = [v for v in values if v not in allowed]
        if bad:
            raise ValidationError({name: [f"Invalid value(s): {', '.join(bad)}. Allowed: {', '.join(allowed)}."]})
    return values


def parse_bool(params, name):
    raw = params.get(name)
    if raw is None or raw == "":
        return None
    lowered = raw.lower()
    if lowered in {"true", "1", "yes"}:
        return True
    if lowered in {"false", "0", "no"}:
        return False
    raise ValidationError({name: ["Must be true or false."]})