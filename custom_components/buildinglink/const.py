"""Constants for the BuildingLink integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "buildinglink"

CONF_DEVICE_ID: Final = "device_id"
CONF_FCM_CREDENTIALS: Final = "fcm_credentials"
CONF_REFRESH_TOKEN: Final = "refresh_token"

SCAN_INTERVAL: Final = timedelta(minutes=5)
PUSH_RETRY_COOLDOWN_SECONDS: Final = 300

# BuildingLink OAuth2 (PKCE) & API endpoints.
# Subdomain portals (e.g. mybuilding.buildinglink.com) authenticate via the
# central BuildingLink IdentityServer at auth.buildinglink.com.
AUTH_HOST: Final = "https://auth.buildinglink.com"
AUTHORIZE_URL: Final = f"{AUTH_HOST}/connect/authorize"
TOKEN_URL: Final = f"{AUTH_HOST}/connect/token"

CLIENT_ID: Final = "android-resident-app"
REDIRECT_URI: Final = "com.buildinglink.resident://oidc-callback"
SCOPE: Final = "offline_access internal_resident_app_apis openid uuids"

PROPERTIES_HOST: Final = "https://properties-us1.buildinglink.com"
AUTHORIZED_PROPERTIES_PATH: Final = "/property/authorized-properties"

EVENTLOG_HOST: Final = "https://eventlog-us1.buildinglink.com"
EVENTLOG_PACKAGES_PATH: Final = "/event-log/integrations/resident-all"

PUSH_HOST: Final = "https://pushnotifications-us1.buildinglink.com"
PUSH_DEVICE_REGISTRATION_PATH: Final = "/device-registration"
PUSH_APPLICATION_ID: Final = 7

# Public client identifiers embedded in the BuildingLink Android resident app
# (identify the client application, not per-user secrets).
API_KEY: Final = "hylwvvmjdgc45mt9kab1agriyvuh0nig9qx8djmu"

FCM_PROJECT_ID: Final = "buildinglink-mobile"
FCM_APP_ID: Final = "1:1079754715321:android:5389453c106b34b6"
FCM_API_KEY: Final = "AIzaSyAFwzxrt2Xkn2UKQbNsRRqzx22wEExvzHg"
FCM_SENDER_ID: Final = "1079754715321"

USER_AGENT: Final = (
    "ResidentApp/3.9.48 "
    "(com.buildinglink.mainapp; build:868; Android 15) "
    "okhttp/4.12.0"
)

TOKEN_EXPIRY_MARGIN_SECONDS: Final = 60
REQUEST_TIMEOUT_SECONDS: Final = 30
MAX_REDIRECT_HOPS: Final = 10
