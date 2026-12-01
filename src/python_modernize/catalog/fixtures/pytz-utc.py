#//@ python: 3.11
#//@ deps: pytz
import pytz
from datetime import datetime

started = datetime.now(tz=pytz.utc)  #~ pytz-utc
localized = pytz.utc.localize(datetime(2024, 1, 1))
