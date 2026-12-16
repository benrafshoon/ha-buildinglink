"""Constants for the BuildingLink integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "buildinglink"

CONF_DEVICE_ID: Final = "device_id"
CONF_REFRESH_TOKEN: Final = "refresh_token"
CONF_PROPERTY_NAME: Final = "property_name"

SCAN_INTERVAL: Final = timedelta(minutes=5)

# BuildingLink OAuth2 (PKCE) & API endpoints.
# Subdomain portals (e.g. mybuilding.buildinglink.com) authenticate via the
# central BuildingLink IdentityServer at auth.buildinglink.com.
AUTH_HOST: Final = "https://auth.buildinglink.com"
AUTHORIZE_URL: Final = f"{AUTH_HOST}/connect/authorize"
TOKEN_URL: Final = f"{AUTH_HOST}/connect/token"

CLIENT_ID: Final = "ios-resident-app"
REDIRECT_URI: Final = "com.buildinglink.resident://oidc-callback"
SCOPE: Final = "offline_access internal_resident_app_apis openid uuids"

API_HOST: Final = "https://api.buildinglink.com"
AUTHORIZED_PROPERTIES_PATH: Final = (
    "/Properties/AuthenticatedUser/v1/property/authorized-properties"
)

EVENTLOG_HOST: Final = "https://eventlog-us1.buildinglink.com"
EVENTLOG_PACKAGES_PATH: Final = "/event-log/integrations/resident-all"

# Public client keys embedded in the BuildingLink resident client (identify
# the client application, not per-user secrets).
EVENTLOG_API_KEY: Final = "hylwvvmjdgc45mt9kab1agriyvuh0nig9qx8djmu"
APIM_SUBSCRIPTION_KEY: Final = "44bfe3e668e84af5b21ed663a5448595"

USER_AGENT: Final = (
    "ResidentApp/3.9.45 "
    "(com.buildinglink.BuildingLink; build:796; iOS 26.3) "
    "Alamofire/5.10.2"
)

TOKEN_EXPIRY_MARGIN_SECONDS: Final = 60
REQUEST_TIMEOUT_SECONDS: Final = 30
MAX_REDIRECT_HOPS: Final = 10

ATTRIBUTION: Final = "Data provided by BuildingLink"
