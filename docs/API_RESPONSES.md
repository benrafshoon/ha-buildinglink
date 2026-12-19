# Observed BuildingLink API Responses

Sanitized examples of actual responses received from BuildingLink's production US APIs and FCM push channel. All keys, nesting, and value types match the live payloads verbatim; personal, property, tracking, UUID, timestamp, token, and signed-URL values have been redacted.

---

## 1. EventLog Open Packages

### `GET https://eventlog-us1.buildinglink.com/event-log/integrations/resident-all`

Query parameters:

```text
$expand=Location,Type&$filter=IsOpen eq true and Type/IsShownOnTenantHomePage eq true&device-id=<device-uuid>
```

*(Calling with `$expand=Location,Type,Authorizations` and no `$filter` returned an identical payload.)*

#### `200 OK` (1 open package)

```json
{
  "lastRecordVersion": null,
  "entities": [
    {
      "id": "00000000-0000-0000-0000-000000000000",
      "legacyId": null,
      "counter": 1000000000,
      "openComment": "TBA000000000000",
      "openUtc": "2026-01-01T12:00:00.0000000Z",
      "eventType": {
        "id": "00000000-0000-0000-0000-000000000000",
        "legacyId": 100000,
        "groupId": "00000000-0000-0000-0000-000000000000",
        "iconBlobId": "00000000-0000-0000-0000-000000000000",
        "iconUrl": "https://blobs-us1.buildinglink.com/eventlog/icon/00000000-0000-0000-0000-000000000000?Expires=1800000000&Signature=<redacted>&Key-Pair-Id=<redacted>",
        "isActive": true,
        "abbreviatedDescription": "Amazon",
        "eventBackgroundColor": "8be5f6",
        "eventFontColor": "000000",
        "isOnCloseAuthorizationEnabled": false
      },
      "eventLocation": null,
      "pickupAuthorization": null
    }
  ]
}
```

Notes:
- `eventLocation` is `null` when staff do not assign a storage location; when populated (per BuildingLink's `BLEventLocation` DTO), it is `{"id": "<uuid>", "description": "<location>", "isActive": true}`.
- `iconUrl` returns a 97×97 RGBA PNG cardboard-box icon with `Content-Type: binary/octet-stream`.

#### `200 OK` (no open packages)

```json
{
  "lastRecordVersion": null,
  "entities": []
}
```

---

## 2. Authorized Properties

### `GET https://properties-us1.buildinglink.com/property/authorized-properties?TypeNodeFilter=/5/&device-id=<device-uuid>`

#### `200 OK`

```json
{
  "firstName": "<firstName>",
  "lastName": "<lastName>",
  "parentUserId": null,
  "authorizedProperties": {
    "count": 1,
    "data": [
      {
        "id": "00000000-0000-0000-0000-000000000000",
        "legacyId": 1000,
        "name": "<propertyName>",
        "imageUrl": "https://blobs-us1.buildinglink.com/properties/customization/00000000-0000-0000-0000-000000000000?Expires=1800000000&Signature=<redacted>&Key-Pair-Id=<redacted>",
        "country": "US",
        "city": "<city>",
        "state": "<state>",
        "phone": "<phone>",
        "streetAddress": "<streetAddress>",
        "zipCode": "<zipCode>",
        "userId": 1000000,
        "loginId": "00000000-0000-0000-0000-000000000000",
        "loginCreatedAt": "2024-01-01T00:00:00.0000000Z",
        "timeZoneId": 1,
        "timeZoneName": "Eastern Time (US & Canada)",
        "timeZoneCode": "America/New_York",
        "currencyCode": "USD",
        "useInternationalPhoneFormat": false,
        "latitude": 0.0,
        "longitude": 0.0,
        "occupancy": "<unit>",
        "manualDefaultEmailAddress": null,
        "isManualEmployeeEmailAddress": false,
        "hasPermissionToEnter": null,
        "managementCompanyName": "<managementCompanyName>",
        "occupantNames": []
      }
    ]
  }
}
```

---

## 3. OAuth2 Token Endpoint

### `POST https://auth.buildinglink.com/connect/token`

#### `200 OK` (authorization code exchange or refresh token grant)

```json
{
  "access_token": "<jwt>",
  "expires_in": 900,
  "token_type": "Bearer",
  "refresh_token": "<refresh_token>",
  "scope": "internal_resident_app_apis openid uuids api_identity offline_access"
}
```

#### `400 Bad Request` (expired, revoked, or mismatched-client refresh token)

```json
{
  "error": "invalid_grant"
}
```

---

## 4. Push Device Registration

### `https://pushnotifications-us1.buildinglink.com/device-registration`

#### `POST /device-registration?device-id=<device-uuid>` -> `201 Created`

Request body:

```json
{
  "deviceId": "00000000-0000-0000-0000-000000000000",
  "applicationId": 7,
  "pnsHandle": "<fcm-token>",
  "isActive": true
}
```

Response body:

```json
{
  "createUserId": "00000000-0000-0000-0000-000000000000",
  "currentUserId": "00000000-0000-0000-0000-000000000000",
  "isActive": true,
  "pnsHandle": "<fcm-token>"
}
```

#### `GET /device-registration?deviceId=<device-uuid>&applicationId=7&device-id=<device-uuid>` -> `200 OK`

```json
{
  "createUserId": "00000000-0000-0000-0000-000000000000",
  "currentUserId": "00000000-0000-0000-0000-000000000000",
  "isActive": true,
  "pnsHandle": "<fcm-token>"
}
```

#### `GET` or `PATCH` on an unregistered `deviceId` -> `404 Not Found`

```json
{
  "title": "Invalid Key",
  "status": 404,
  "detail": "Device registration with DeviceId=00000000-0000-0000-0000-000000000000 and ApplicationId=<internal-app-uuid> was not found."
}
```

#### `PATCH /device-registration?deviceId=<device-uuid>&applicationId=7&device-id=<device-uuid>` -> `204 No Content`

Request body:

```json
{
  "pnsHandle": "<fcm-token>",
  "isActive": true
}
```

Response body: empty (`204 No Content`).

---

## 5. Incoming FCM Push Payload (Decrypted from MCS)

Received via Google's MCS stream (`mtalk.google.com:5228`) ~0.56 seconds after a package was logged in EventLog, Web Push (`aesgcm`) encrypted with unpadded base64url `crypto-key` / `encryption` headers.

Decrypted JSON structure:

```json
{
  "from": "1079754715321",
  "priority": "normal",
  "notification": {
    "title": "Incoming Delivery - <propertyName>",
    "body": "<22-char notification body>"
  },
  "fcmMessageId": "00000000-0000-0000-0000-000000000000"
}
```

Notes:
- Top-level keys observed: `["fcmMessageId", "from", "notification", "priority"]` (no `data` object).
- `persistent_id` format on MCS `DataMessageStanza`: `0:<epoch_microseconds>%<hex_id>`.

---

## 6. Notification Subscriptions (Email / SMS / Voice Preferences)

### `GET https://notificationdispatcher-us1.buildinglink.com/notification-subscription?device-id=<device-uuid>`

#### `200 OK`

```json
{
  "userFullName": "<userFullName>",
  "propertyId": "00000000-0000-0000-0000-000000000000",
  "propertyName": "<propertyName>",
  "userId": "00000000-0000-0000-0000-000000000000",
  "subscriptionTypeCategory": [
    {
      "id": "00000000-0000-0000-0000-000000000000",
      "name": "Notifications from Management",
      "subscriptionTypes": [
        {
          "id": "00000000-0000-0000-0000-000000000000",
          "name": "<subscriptionTypeName>",
          "sortOrder": 6,
          "communicationChannels": [
            {
              "id": "00000000-0000-0000-0000-000000000000",
              "name": "<channelName>",
              "isSelected": true,
              "disabled": false,
              "digests": [
                {
                  "id": "00000000-0000-0000-0000-000000000000",
                  "name": "<digestName>",
                  "sortOrder": 1
                }
              ],
              "selectedDigest": "00000000-0000-0000-0000-000000000000"
            }
          ]
        }
      ]
    }
  ]
}
```
