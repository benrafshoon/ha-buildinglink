# BuildingLink Home Assistant Integration

Custom Home Assistant integration for tracking waiting packages from BuildingLink resident portals.

## How It Works

- Authenticates against BuildingLink's central OAuth2/OIDC service (`auth.buildinglink.com`) using Authorization Code + PKCE (`ios-resident-app`), validates OAuth `state`, and persists the OAuth2 `refresh_token` in the config entry.
- Serializes token refreshes with an `asyncio.Lock` and renews tokens via `POST /connect/token` rather than re-submitting the HTML login form.
- Uses Home Assistant's non-blocking SSL context via `async_create_clientsession` with an isolated cookie jar for interactive logins.
- Polls open packages every **5 minutes** from `eventlog-us1.buildinglink.com/event-log/integrations/resident-all` and fetches property metadata from `api.buildinglink.com/Properties/AuthenticatedUser/v1/property/authorized-properties`.
- Zero external Python package requirements (`requirements: []`); uses Python stdlib `html.parser` and Home Assistant's built-in `aiohttp`.

For full API notes, see [docs/BUILDINGLINK_API.md](docs/BUILDINGLINK_API.md).

## Entities

- **Sensor (`sensor.<property>_packages`)**: Count of open packages (`state_class: measurement`, unit `packages`, range-based icons via `icons.json`).
  - Attributes: `packages` (live list of `{id, carrier, location, tracking, comment, received, counter}`, excluded from recorder via `_unrecorded_attributes`) and `latest_package` (recorded).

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
        {% set pkg = state_attr('sensor.buildinglink_packages', 'latest_package') or {} %}
        {{ pkg.carrier | default('Package') }} at {{ pkg.location | default('mailroom') }}
        ({{ states('sensor.buildinglink_packages') }} waiting).
```

## Troubleshooting

- **Expired credentials:** Home Assistant prompts for reauthentication automatically when BuildingLink rejects stored credentials or refresh tokens.
- **Rate limiting / Cloudflare:** HTTP `429` responses back off using the server's `Retry-After` header; transient Cloudflare interstitials mark entities unavailable until the next successful poll.
- **Debug logging:** Enable debug logs in `configuration.yaml`:
  ```yaml
  logger:
    logs:
      custom_components.buildinglink: debug
  ```

## Removal

1. Go to **Settings -> Devices & Services -> BuildingLink**, open the entry menu (**⋮**), and select **Delete**.
2. Uninstall **BuildingLink** from HACS (or remove `custom_components/buildinglink` manually) and restart Home Assistant.

## Known Limitations

- BuildingLink's resident API only exposes currently open deliveries; historical/closed deliveries return `403` on resident accounts. Home Assistant records package count and `latest_package` history going forward.
- Currently targets BuildingLink's US EventLog host (`eventlog-us1.buildinglink.com`).
