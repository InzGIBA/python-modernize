#//@ python: 3.11
import datetime
from datetime import timezone

now = datetime.datetime.now(timezone.utc)  #~ datetime-utc
stamp = datetime.datetime.now(datetime.timezone.utc)  #~ datetime-utc
fixed = timezone.utc  #~ datetime-utc
short = datetime.UTC
