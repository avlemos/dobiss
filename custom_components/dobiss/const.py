"""Constants for Dobiss integration"""

DOMAIN = "dobiss"
PLATFORMS = ["light", "fan", "switch", "cover"]

DEFAULT_PORT = 10001
DEFAULT_SCAN_INTERVAL = 10
# Lower bound for the polling interval: each cycle opens a fresh TCP connection
# to the controller, so don't allow values that would hammer it in a tight loop.
MIN_SCAN_INTERVAL = 1
