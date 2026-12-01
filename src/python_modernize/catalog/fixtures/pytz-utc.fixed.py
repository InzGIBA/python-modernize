import pytz
from datetime import datetime

started = datetime.now(tz=datetime.UTC)
localized = pytz.utc.localize(datetime(2024, 1, 1))
