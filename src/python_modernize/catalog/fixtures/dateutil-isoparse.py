#//@ python: 3.11
#//@ deps: python-dateutil
from dateutil.parser import isoparse
from dateutil import parser

updated = isoparse(row["updated_at"])  #~ dateutil-isoparse
loose = parser.parse(row["when"])
