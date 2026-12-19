# BuildingLink Push Notifications & Android App Technical Reference

Observed push-notification architecture, Firebase Cloud Messaging (FCM) configuration, device-registration API, and notification-preference endpoints extracted from the official BuildingLink Android Resident App (`com.buildinglink.mainapp`, `versionName: 3.9.48`, `versionCode: 868`) and verified against Google's FCM registration endpoint.

BuildingLink does not publish a public push or webhook API for residents; all endpoints and client identifiers below are undocumented internal interfaces subject to change without notice.

---

## 1. Summary

- **No web push, WebSocket, SignalR, SSE, or resident webhook API exists** in BuildingLink's web portal bundles (`@buildinglink/vue-event-log`, `@buildinglink/vue-resident-dashboard`, `@buildinglink/vue-notification-settings`, `@buildinglink/ts-api-client`).
- **Mobile push uses direct Firebase Cloud Messaging (FCM)** on Android (`BLFirebaseMessagingService`), not a third-party push SDK wrapper.
- **No Play Integrity or Firebase App Check enforcement on push registration:** The only `IntegrityManagerFactory` usage in the Android APK is inside the Stripe payments SDK (`com.stripe.attestation`). Python's `firebase-messaging` (`FcmPushClient.checkin_or_register()`) obtains an FCM token against BuildingLink's Firebase project with no SHA-1 or attestation restriction.
- **Push notifications are toggled per device, not per category:** Enabling push is a single boolean (`isActive: true`) on a `(deviceId, applicationId)` device registration. Per-category preferences (`notification-subscription`) only govern Email, SMS, and Voice Message channels.

---

## 2. Android App Identity & Firebase Client Config

Extracted from `com.buildinglink.mainapp` `v3.9.48` (`res/values/strings.xml`, `LoginFragment.java`, `vpa.java`, `pr0.java`):

### Firebase Configuration (Public Client Identifiers)

| Field | Resource Key (`res/values/strings.xml`) | Value |
| :--- | :--- | :--- |
| Android Package | `AndroidManifest.xml` | `com.buildinglink.mainapp` |
| Project ID | `project_id` | `buildinglink-mobile` |
| Messaging Sender ID | `gcm_defaultSenderId` | `1079754715321` |
| App ID | `google_app_id` | `1:1079754715321:android:5389453c106b34b6` |
| API Key | `google_api_key` | `AIzaSyAFwzxrt2Xkn2UKQbNsRRqzx22wEExvzHg` |

These are static client configuration identifiers compiled from `google-services.json` into the public APK (not per-user secrets).

### Android OAuth & HTTP Client Details

- **OAuth client:**
  - `client_id`: `android-resident-app`
  - `redirect_uri`: `com.buildinglink.resident://oidc-callback`
  - `scope`: `offline_access internal_resident_app_apis uuids openid` *(same scopes as `ios-resident-app`)*
- **HTTP headers (`vpa.java`, `pr0.java`):**
  - `User-Agent`: `ResidentApp/3.9.48 (com.buildinglink.mainapp; build:868; Android <release>) okhttp/<version>`
  - `Authorization`: `Bearer <access_token>`
  - `X-API-Key`: `hylwvvmjdgc45mt9kab1agriyvuh0nig9qx8djmu` *(for `*-us1.buildinglink.com` hosts, including `pushnotifications-us1` and `notificationdispatcher-us1`)*
  - `Ocp-Apim-Subscription-Key`: `5828f1effc0e4cbf88cc61c1fd38fa68` *(Android production APIM key for `api.buildinglink.com`)*
  - `X-Correlation-ID`: `<uuid>`
  - Query parameter appended to requests: `device-id=<uuid>`

---

## 3. Push-Token Registration API

Push notifications are enabled or disabled by creating/updating a device registration keyed by `(deviceId, applicationId)`. Because each registration uses a distinct `deviceId` UUID, registering Home Assistant with its own UUID does not overwrite a physical phone's push registration.

### Primary AWS Endpoint (`https://pushnotifications-us1.buildinglink.com`)

Used when feature flag `PUSH_NOTIFICATIONS_CHANNEL` (`1017`) is enabled (`vo8.java`, `t36.java`, `lc1.java`, `pc1.java`, `nc1.java`):

| Operation | Method & Path | Request / Response |
| :--- | :--- | :--- |
| Fetch registration | `GET /device-registration?deviceId=<uuid>&applicationId=7&device-id=<uuid>` | Returns `{"createUserId": "...", "currentUserId": "...", "isActive": true, "pnsHandle": "..."}` |
| Create registration | `POST /device-registration?device-id=<uuid>` | Body: `{"deviceId": "<uuid>", "applicationId": 7, "pnsHandle": "<fcm_token>", "isActive": true}` |
| Update / toggle | `PATCH /device-registration?deviceId=<uuid>&applicationId=7&device-id=<uuid>` | Body: `{"pnsHandle": "<fcm_token>", "isActive": true}` (`isActive: false` disables push for this device) |

- `applicationId`: `7` (BuildingLink Android Resident App).
- `pnsHandle`: FCM registration token returned by Firebase.
- Required headers: `Authorization: Bearer <access_token>`, `X-API-Key: hylwvvmjdgc45mt9kab1agriyvuh0nig9qx8djmu`, `Accept: application/json`.

### Legacy APIM Endpoint (`https://api.buildinglink.com`)

Fallback used when feature flag `PUSH_NOTIFICATIONS_CHANNEL` (`1017`) is disabled (`x81.java`, `kc1.java`):

- `GET /PushNotifications/AuthenticatedUser/v1/DeviceRegistrations({deviceId},{applicationId})`
- `POST /PushNotifications/AuthenticatedUser/v1/DeviceRegistrations`
- `PATCH /PushNotifications/AuthenticatedUser/v1/DeviceRegistrations({deviceId},{applicationId})`
- PascalCase JSON fields: `ApplicationId`, `DeviceId`, `PnsHandle`, `CurrentUserId`, `IsActive`.
- Requires `Authorization: Bearer <access_token>` and `Ocp-Apim-Subscription-Key: 5828f1effc0e4cbf88cc61c1fd38fa68`.

---

## 4. Per-Category Notification Preferences API (Email / SMS / Voice Only)

BuildingLink's per-category preference endpoints control **Email**, **SMS**, and **Voice Message** notifications, not mobile push (`jzb.java`, `vzb.java`, `tzb.java`, `d0c.java`, `jyb.java`, `iyb.java`):

### Endpoints

- **Primary AWS (`https://notificationdispatcher-us1.buildinglink.com`, `X-API-Key`):**
  - `GET /notification-subscription` -> `{"userId": "...", "userFullName": "...", "subscriptionTypeCategory": [{"id": "...", "name": "...", "subscriptionTypes": [...]}]}`
  - `POST /notification-subscription/resident`
    ```json
    {
      "userId": "<uuid>",
      "subscriptionDetails": [
        {
          "subscriptionTypeId": "<uuid>",
          "communicationChannelId": "<uuid>",
          "digestId": "<uuid>",
          "isActive": true
        }
      ]
    }
    ```
- **Legacy APIM (`https://api.buildinglink.com`, `Ocp-Apim-Subscription-Key`):**
  - `GET /Preferences/Resident/v1/GetResidentNotificationPreferences()`
  - `POST /Preferences/Resident/v1/UpdateResidentNotificationPreferences`

### Delivery Channel UUIDs (`jyb.java`)

| Channel | UUID |
| :--- | :--- |
| `Email` | `f78187c3-b7cc-4acf-a5cd-2573d1bee0d0` |
| `Sms` | `758e4213-19fe-4589-a57e-9124ae4bb887` |
| `VoiceMessage` | `a3ae3436-7e7d-4ff1-8206-ed82acd55b01` |

### Frequency / Digest UUIDs (`iyb.java`)

| Frequency | UUID |
| :--- | :--- |
| `DailyMorningDigest` | `0ebc210c-e56b-4bd6-8d22-d8162c05ba97` |
| `AsItOccurs` | `a86c019a-c548-48f7-ba68-eda6aff76539` |

### Subscription Type UUIDs (`d0c.java`)

| Type | UUID | Description |
| :--- | :--- | :--- |
| `NewEventsNotification` | `54a344a5-0fd5-44e6-b44e-f6809976dad4` | Packages, deliveries, pickups, etc. |
| `StaffSendsEmailToResidents` | `04dd5ee1-7552-4ebd-9aa3-ecdcb18ac17d` | Routine emails / notices from management |
| `NewMaintenanceRequestsNotification` | `b37b516d-4f69-437c-affb-70aeaf15375e` | Maintenance request updates |
| `SurveyNotification` | `40a90ead-34fb-4a05-ad56-12315e07d23f` | New survey questions |
| `CalendarNotification` | `2e561b6f-cf4d-4a34-8df7-686654bb1ec7` | Calendar event notifications |
| `KeyLinkSystemNotification` | `0bd717aa-f622-47b8-83ab-32546ec0c88d` | Keys returned or removed |
| `NewBulletinBoardPostNotification` | `00fb2b91-15bf-4a7b-b82c-e6b6f0e596a1` | New Bulletin Board posts |
| `FriendRequestNotification` | `0e84cd07-7954-458a-bb39-4eec936e19e3` | NeighborNet friend requests |

---

## 5. Incoming Push Message Handling & Integration Implications

- **Client-side handling (`BLFirebaseMessagingService.java`, `yc1.java`, `HomeActivity.java`):**
  - BuildingLink pushes arrive as generic FCM `RemoteMessage` notifications (`notification.title`, `notification.body`) grouped under `com.buildinglink.mainapp.GENERIC`.
  - The app does not switch on push event types client-side; opening any notification launches `HomeActivity` and triggers an immediate full data sync.
  - The only specialized `RemoteMessage` consumer in the APK (`ox8.java`, `t8.java`) is the optional FDimatelec / Ipassan door-access SDK (`com.fdimatelec.accesssdk`).
- **Home Assistant push integration design considerations:**
  - **Dependency:** Listening for FCM pushes in Python requires `firebase-messaging` in `manifest.json` `requirements` (already included in Home Assistant Core for `ring`), replacing the zero-dependency `requirements: []` footprint.
  - **Refresh strategy:** Incoming package arrival pushes have been verified end-to-end (~0.56s latency); whether BuildingLink also emits an FCM push when a package is picked up (closed) is unverified, so the FCM callback triggers an immediate `coordinator.async_request_refresh()` against `/event-log/integrations/resident-all` while keeping the 5-minute poll active to detect pickups and recover if the MCS connection drops.
  - **State persistence:** Persist the FCM `credentials` dict (returned by `FcmPushClient`) and `deviceId` UUID in the config entry so Home Assistant reuses the same FCM checkin and BuildingLink device registration across restarts, and deactivates (`isActive: false`) on unload/removal if desired.
  - **Additional AWS microservice hosts observed in the Android APK (`pr0.java`):**
    `pushnotifications-us1`, `notificationdispatcher-us1`, `eventlog-us1`, `maintenance-us1`, `users-us1`, `residentpassports-us1`, `bulletinboard-us1`, `contentcreatorv2-us1`, `frontdeskinstructions-us1`, `tipping-us1`, `properties-us1`, `intgbrivo-us1`, `intgtlj-us1`, `intgsalto-us1`, `payments-us1`, `calendar-us1`, `betaflags-us1`, `survey-us1`, `amenityreservation-us1`, `applicationversioncontrol-us1`.
