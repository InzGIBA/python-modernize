#//@ python: 3.11
import logging
from logging import Logger, WARN

logging.warn("legacy")  #~ logging-warn
logging.getLogger(__name__).warn("also legacy")  #~ logging-warn
level = logging.WARN  #~ logging-warn
logging.warning("modern")
Logger.warn  #~ logging-warn
