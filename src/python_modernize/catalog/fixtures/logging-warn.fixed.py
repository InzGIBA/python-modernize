import logging
from logging import Logger, WARN

logging.warning("legacy")
logging.getLogger(__name__).warning("also legacy")
level = logging.WARNING
logging.warning("modern")
Logger.warning
