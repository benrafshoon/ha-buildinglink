# BuildingLink Home Assistant Integration

Custom Home Assistant integration for tracking waiting packages from BuildingLink resident portals.

## How It Works

- Authenticates against BuildingLink's central OAuth2/OIDC service (`auth.buildinglink.com`) using Authorization Code + PKCE (`android-resident-app`), validates OAuth `state`, and persists the OAuth2 `refresh_token` in the config entry.
- Serializes token refreshes with an `asyncio.Lock` and renews tokens via `POST /connect/token` rather than re-submitting the HTML login form.
- Uses Home Assistant's non-blocking SSL context via `async_create_clientsession` with an isolated cookie jar for interactive logins.
- Registers a device-specific Firebase Cloud Messaging (FCM) push listener (`firebase-messaging`) with `pushnotifications-us1.buildinglink.com/device-registration` to trigger immediate package refreshes when BuildingLink sends a push notification.
- Keeps a **5-minute** polling interval against `eventlog-us1.buildinglink.com/event-log/integrations/resident-all` (catching package pickups and serving as fallback if push is unavailable) and fetches property metadata from `properties-us1.buildinglink.com/property/authorized-properties`.

For full API notes, see [docs/BUILDINGLINK_API.md](docs/BUILDINGLINK_API.md) and [docs/BUILDINGLINK_PUSH_API.md](docs/BUILDINGLINK_PUSH_API.md).

## Entities

- **Sensor (`sensor.<property>_packages`)**: Count of open packages (`state_class: measurement`, range-based icons via `icons.json`).
  - Attributes: `packages` (live list of `{carrier, location, comment, received}`, excluded from recorder via `_unrecorded_attributes`).

## Installation

### Via HACS (Custom Repository)

1. Open **HACS** in Home Assistant.
2. Open the menu (**⋮**) in the top right and select **Custom repositories**.
3. Add `https://github.com/benrafshoon/ha-buildinglink` with category **Integration**.
4. Find **BuildingLink** in HACS, select **Download**, and restart Home Assistant.

### Manual Installation

1. Copy `custom_components/buildinglink` into your Home Assistant `custom_components/` directory.
2. Restart Home Assistant.

## Setup

1. Go to **Settings -> Devices & Services -> Add Integration**, select **BuildingLink**, and enter your BuildingLink username and password.
2. Use **Reconfigure** from the integration menu to update your credentials in place.

## Customizing the Polling Interval

Following Home Assistant's [`appropriate-polling`](https://developers.home-assistant.io/docs/core/integration-quality-scale/rules/appropriate-polling/) standard, polling defaults to 5 minutes with no polling option in the config flow. To customize the schedule:

1. Open **Settings -> Devices & Services -> BuildingLink -> ⋮ -> System options** and disable **Enable polling for updates**.
2. Create an automation calling `homeassistant.update_entity` on your packages sensor on your preferred schedule.

## Automation Example

Send a notification when the waiting package count increases:

```yaml
alias: "Notify on BuildingLink package arrival"
triggers:
  - trigger: state
    entity_id: sensor.buildinglink_packages
conditions:
  - condition: template
    value_template: >-
      {{ trigger.to_state.state | int(0) > trigger.from_state.state | int(0) }}
actions:
  - action: notify.notify
    data:
      title: "Package arrived"
      message: >-
        {% set pkgs = state_attr('sensor.buildinglink_packages', 'packages') or [] %}
        {% set pkg = pkgs[-1] if pkgs else {} %}
        {{ pkg.carrier | default('Package') }} at {{ pkg.location | default('mailroom') }}
        ({{ states('sensor.buildinglink_packages') }} waiting).
```

## Troubleshooting

- **Expired credentials:** Home Assistant prompts for reauthentication automatically when BuildingLink rejects stored credentials or refresh tokens.
- **Rate limiting / Cloudflare:** HTTP `429` responses back off using the server's `Retry-After` header; transient Cloudflare interstitials mark entities unavailable until the next successful poll.
- **Debug logging:** Enable integration and FCM logs in `configuration.yaml`:
  ```yaml
  logger:
    logs:
      custom_components.buildinglink: debug
      firebase_messaging: info
  ```

## Removal

1. Go to **Settings -> Devices & Services -> BuildingLink**, open the entry menu (**⋮**), and select **Delete**.
2. Uninstall **BuildingLink** from HACS (or remove `custom_components/buildinglink` manually) and restart Home Assistant.

## Known Limitations

- BuildingLink's resident API only exposes currently open deliveries; historical/closed deliveries return `403` on resident accounts. Home Assistant records package count history going forward.
- Package arrival FCM push notifications have been verified end-to-end; whether BuildingLink also sends an FCM push notification when a package is picked up (closed) has not been verified yet, so the 5-minute poll remains active to detect pickups.
- Currently targets BuildingLink's US regional hosts (`eventlog-us1.buildinglink.com`, `properties-us1.buildinglink.com`, `pushnotifications-us1.buildinglink.com`).
