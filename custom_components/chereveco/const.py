"""Constants for the chereveco backup store."""

from datetime import timedelta

DOMAIN = "chereveco"
CONF_RING = "ring"

STORAGE_VERSION = 1
STORAGE_KEY = DOMAIN  # the store's id, the site list and the forgotten rings
SITE_STORAGE_KEY = DOMAIN + ".site.{}"  # one file per site: its key and settings

MANUFACTURER = "chereveco"
STORE_NAME = "Home Assistant"  # how the boards name this store
CONNECTED_S = 15 * 60  # a board is Connected if its hub saw it this recently
TICK = timedelta(minutes=1)  # Connected and Last seen follow the clock this often
POLL_S = 0.5  # the flows follow a pairing this often

SIGNAL_SITE = DOMAIN + "_site_{}"  # sent with nothing when a site's data changes
