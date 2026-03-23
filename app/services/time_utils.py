# app/services/time_utils.py
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from typing import Optional

IST = ZoneInfo("Asia/Kolkata")

def ist_now():
    return datetime.now(tz=IST)

# Indian Standard Time (UTC+05:30)
IST_TZ = timezone(timedelta(hours=5, minutes=30))


def ensure_aware(
    dt: Optional[datetime],
    tz: timezone = IST_TZ,
) -> Optional[datetime]:
    """
    Ensure a datetime is timezone-aware.

    - If dt is None       -> return None
    - If dt is aware      -> return as-is
    - If dt is naive      -> attach the given tz (default: IST)

    We default to IST because RFQ automation is for Millennium (India),
    and you want correct Indian Standard Time in SFDC.
    """
    if dt is None:
        return None

    # Already timezone-aware
    if dt.tzinfo is not None and dt.tzinfo.utcoffset(dt) is not None:
        return dt

    # Naive -> attach default tz (IST by default)
    return dt.replace(tzinfo=tz)
