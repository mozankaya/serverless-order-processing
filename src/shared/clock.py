"""Processing time and reporting date."""

from datetime import datetime, timedelta, timezone

# Europe/Istanbul has used UTC+3 all year since 2016. A fixed offset avoids
# depending on a time zone database in the Lambda runtime.
ISTANBUL = timezone(timedelta(hours=3))


def utc_now():
    return datetime.now(timezone.utc)


def to_timestamp(moment):
    """Format as UTC with a fixed width, so that text order equals time order."""
    text = moment.astimezone(timezone.utc).isoformat(timespec="milliseconds")
    return text.replace("+00:00", "Z")


def to_report_date(moment):
    return moment.astimezone(ISTANBUL).date().isoformat()


def result_time():
    """Return processedAt and reportDate for an order that has a final result."""
    now = utc_now()
    return {"processedAt": to_timestamp(now), "reportDate": to_report_date(now)}
