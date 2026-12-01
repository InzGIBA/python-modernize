#//@ python: 3.11
import datetime
from datetime import utcnow, utcfromtimestamp

stamp = utcnow()  #~ datetime-utcnow
created = utcfromtimestamp(1_700_000_000)  #~ datetime-utcnow
aware = datetime.datetime.now(datetime.UTC)
