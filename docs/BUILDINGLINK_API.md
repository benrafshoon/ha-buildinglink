# BuildingLink API Technical Reference

Observed architecture, authentication flows, and resident API surface for BuildingLink, verified via live read-only probes against a US resident account and inspection of BuildingLink's production frontend bundles (`@buildinglink/vue-event-log`, `@buildinglink/js-shared-config-micro`, and `@buildinglink/ts-api-client`).

BuildingLink does not publish a public self-serve resident API; all endpoints and client keys below are undocumented internal interfaces subject to change without notice.

For Android app Firebase Cloud Messaging (FCM) configuration, push-token registration, and notification-preference endpoints, see [BUILDINGLINK_PUSH_API.md](BUILDINGLINK_PUSH_API.md). For sanitized examples of observed live API responses, see [API_RESPONSES.md](API_RESPONSES.md).

---

## 1. High-Level Architecture

BuildingLink separates identity, web UI, and domain APIs across three layers:

1. **Central Identity Server (`https://auth.buildinglink.com`)**
   - Standard OpenID Connect / OAuth 2.0 server (ASP.NET Core IdentityServer).
   - Property-specific subdomains (`https://<property>.buildinglink.com`) and `https://www.buildinglink.com` all redirect to `auth.buildinglink.com` for login.
2. **Domain API Gateways**
   - **AWS regional microservices (`https://<service>-us1.buildinglink.com`):** Require `Authorization: Bearer <access_token>` and static header `X-API-Key`.
   - **Azure API Management (`https://api.buildinglink.com`):** Requires `Authorization: Bearer <access_token>` and static header `Ocp-Apim-Subscription-Key`.
3. **Web Portal (`https://<property>.buildinglink.com`)**
   - Legacy ASP.NET WebForms shell (`/v2/...`) wrapping SystemJS / single-spa Vue micro-frontends hosted on `https://frontend-assets.buildinglink.com`.
   - Protected by Cloudflare Bot Management (`__cf_bm`, `__cflb` cookies).

---

## 2. Authentication & Identity (`https://auth.buildinglink.com`)

### OIDC Discovery (`/.well-known/openid-configuration`)
- `issuer`: `https://auth.buildinglink.com`
- `authorization_endpoint`: `https://auth.buildinglink.com/connect/authorize`
- `token_endpoint`: `https://auth.buildinglink.com/connect/token`
- `userinfo_endpoint`: `https://auth.buildinglink.com/connect/userinfo`
- `revocation_endpoint`: `https://auth.buildinglink.com/connect/revocation`
- `scopes_supported`: `openid`, `profile`, `email`, `phone`, `address`, `groups`, `buildinglink`, `aware`, `uuids`, `mobile_app_read`, `offline_access`

### Flow A: iOS Resident App (OAuth2 Authorization Code + PKCE)
Used by the native mobile app and this integration because it issues a `refresh_token` for routine renewal via JSON POST without re-scraping HTML login forms.

- **Client parameters:**
  - `client_id`: `ios-resident-app`
  - `redirect_uri`: `com.buildinglink.resident://oidc-callback`
  - `response_type`: `code`
  - `code_challenge_method`: `S256`
  - `scope`: `offline_access internal_resident_app_apis openid uuids`
  - `User-Agent`: `ResidentApp/3.9.45 (com.buildinglink.BuildingLink; build:796; iOS 26.3) Alamofire/5.10.2`
- **Steps:**
  1. `GET /connect/authorize?...` -> `302` to `/Account/Login?ReturnUrl=...`.
  2. `GET /Account/Login?...` -> `200` HTML form (`<form id="form1" action="" method="post">`) with hidden fields `ReturnUrl`, `__RequestVerificationToken`, and `RememberLogin=false`, plus `Username` and `Password`. No CAPTCHA is present on standard logins.
  3. `POST` credentials + hidden fields back to the login page URL -> `302` through `/connect/authorize/callback?...` -> `302` to `com.buildinglink.resident://oidc-callback?code=...&state=...`. (Invalid credentials re-render the `200` login form.)
  4. `POST /connect/token` (`grant_type=authorization_code`, `client_id`, `code`, `redirect_uri`, `code_verifier`) -> returns `access_token` (~15 min lifetime), `refresh_token`, and `expires_in`.
  5. Subsequent refreshes: `POST /connect/token` (`grant_type=refresh_token`, `client_id`, `refresh_token`).

### Flow B: Web Portal OIDC (`bl-web` + SPA Silent Renew)
Used by `<property>.buildinglink.com` browsers:
1. `GET https://<property>.buildinglink.com/v2/global/login/login.aspx` returns an HTML page with an inline JS redirect (`window.top.location.href = "https://auth.buildinglink.com/connect/authorize?client_id=bl-web&response_mode=form_post&response_type=code%20id_token%20token&..."`).
2. Submitting credentials returns a `200` auto-submit HTML form targeting `https://<property>.buildinglink.com/v2/oidc-callback` containing hidden inputs: `access_token`, `code`, `expires_in`, `id_token`, `scope`, `session_state`, `state`, `token_type`.
3. The web SPA can also run a second silent-renew OIDC authorize hop (`client_id=bldev-5de7b827f6c6fc02789b950e`, `prompt=none`, `id_token_hint`, `scope=openid profile email buildinglink internal_website_apis uuids`) to obtain an SPA Bearer token in the redirect fragment.

### JWT Claims & `/connect/userinfo`
Decoded `ios-resident-app` access token claim keys:
```text
amr, aud, auth_time, board_member, client_id, exp, iat, idp, iss, iss_proof,
mgmt_company_id, name, nbf, physical_unit_id, preferred_username, property_id,
property_master_id, read_only, role, scope, sid, sub, sub_uuid,
unit_occupancy_id, updated_at, user_type_id, user_type_node, zoneinfo
```
Granted scopes on the access token: `internal_resident_app_apis`, `openid`, `uuids`, `api_identity`, `offline_access`.

`GET https://auth.buildinglink.com/connect/userinfo` returns `200` with numeric and UUID identifiers only:
```text
sub, sub_uuid, legacy_user_id, mgmt_company_id, mgmt_company_uuid,
property_id, property_master_id, property_uuid, property_master_uuid,
physical_unit_id, physical_unit_uuid, unit_occupancy_id, unit_occupancy_uuid
```
Human-readable names (`property_name`, `physical_unit_name`) are **not** included in the `ios-resident-app` JWT or `/connect/userinfo`; property names come from `authorized-properties` below.

---

## 3. Gateways & Public Client Headers

| Host Pattern | Required Auth Header | Client Key Header | Common Query / Extra Headers |
| :--- | :--- | :--- | :--- |
| `https://<service>-us1.buildinglink.com` | `Authorization: Bearer <token>` | `X-API-Key: hylwvvmjdgc45mt9kab1agriyvuh0nig9qx8djmu` | `X-Correlation-Id: <uuid>`, `device-id=<uuid>` |
| `https://api.buildinglink.com` | `Authorization: Bearer <token>` | `Ocp-Apim-Subscription-Key: 44bfe3e668e84af5b21ed663a5448595` | `X-Correlation-Id: <uuid>`, `device-id=<uuid>` |

Both keys are static public client identifiers embedded in BuildingLink's mobile app and frontend bundles (not per-user secrets). Some APIM routes (such as `SiteSettings/Resident/v1/BuildingSettings`) reject the iOS APIM key with `401` and require a separate frontend subscription key.

---

## 4. EventLog / Packages API (`https://eventlog-us1.buildinglink.com`)

From BuildingLink's generated `EventLogResidentV2` TypeScript client (bundled inside `@buildinglink/vue-event-log`), resident accounts have exactly **4** EventLog endpoints:

| Endpoint | Method | Client Method | Status (Resident) | Notes |
| :--- | :--- | :--- | :---: | :--- |
| `/event-log/integrations/resident-all` | `GET` | `EventLogGetForResidentAppAsync` | `200` | iOS app endpoint; supports OData `$expand` and `$filter`; returns `{"lastRecordVersion": ..., "entities": [...]}`. |
| `/event-log/resident` | `GET` | `EventLogGetResidentOpenEventLogsAsync` | `200` | Web SPA endpoint; optional `eventTypeGroupId` query param; returns bare JSON array `[...]`. |
| `/settings/resident` | `GET` | `SettingGetResidentSettingsAsync` | `200` | Returns `{"alternateNameId": <str\|null>, "isModuleActive": <bool>}`. |
| `/event-log/integrations/authorize` | `POST` | `EventLogAuthorize` | — | Submits pickup authorization (write endpoint; not probed). |

### Comparison: `resident-all` vs. `resident`
- **`/event-log/integrations/resident-all`:**
  - Query parameters used by iOS app: `$expand=Location,Type,Authorizations&$filter=IsOpen eq true and Type/IsShownOnTenantHomePage eq true&device-id=<uuid>` (`Authorizations` can be omitted if unused).
  - Returns `{"lastRecordVersion": <str|null>, "entities": [...]}`.
  - Per-entity fields: `id`, `legacyId`, `counter`, `openComment`, `openUtc`, nested `eventType` (`id`, `legacyId`, `groupId`, `iconBlobId`, `iconUrl`, `isActive`, `abbreviatedDescription`, `eventBackgroundColor`, `eventFontColor`, `isOnCloseAuthorizationEnabled`), nested `eventLocation` (`id`, `description`, `isActive`), and `pickupAuthorization`.
- **`/event-log/resident`:**
  - Called by the web SPA with no OData parameters (`eventTypeGroupId` optional).
  - Returns a bare JSON array with flat fields (`id`, `eventTypeName`, `openComment`, `openUtc`); no expanded `location` object, `counter`, or `eventType` metadata.

### Historical / Closed Deliveries (Not Accessible to Residents)
All paginated and historical EventLog endpoints belong to `EventLogPropertyEmployeeV3` and return `403` for resident tokens:
- `GET /event-log/open-event-logs-count` -> `403`
- `GET /event-log/page` -> `403`
- `GET /event-log/web/page` -> `403`
- `GET /event-log/latest` -> `403`
- `GET /event-log/resident/closed` -> `403`
- `GET /event-log/resident/history` -> `403`
- `GET /event-log/event-types` -> `405` (only `POST` for SysAdmin)

Passing `includeClosed=true`, `isOpen=false`, or `$filter=IsOpen eq false` to `/event-log/resident` or `/event-log/integrations/resident-all` still returns only open deliveries. The web SPA router only defines `/resident/` -> `open-deliveries/`, and legacy ASP.NET paths (`/v2/tenant/Deliveries/ClosedDeliveries.aspx`, `DeliveryHistory.aspx`, `PastDeliveries.aspx`, `MyDeliveries.aspx`) return HTTP `200` with `<title>Server Error</title>`.

---

## 5. Other Verified Live Resident Endpoints

All endpoints below were probed with an `ios-resident-app` Bearer token:

### Properties (`api.buildinglink.com`, APIM key)
- **`GET /Properties/AuthenticatedUser/v1/property/authorized-properties?TypeNodeFilter=/5/`** -> `200`
  - Top-level keys: `firstName`, `lastName`, `parentUserId`, `authorizedProperties: {count, data: [...]}`
  - Each `data[]` property item contains:
    ```text
    id (UUID), legacyId (int), name, managementCompanyName, streetAddress, city,
    state, zipCode, country, latitude, longitude, phone, currencyCode,
    timeZoneCode, timeZoneId, timeZoneName, imageUrl, occupancy (str),
    occupantNames, loginId, loginCreatedAt, userId, hasPermissionToEnter,
    isManualEmployeeEmailAddress, manualDefaultEmailAddress,
    useInternationalPhoneFormat
    ```

### Authenticated User Profile (`users-us1.buildinglink.com`, `X-API-Key`)
- **`GET /users/authenticated`** -> `200`
  - Keys: `id` (UUID), `legacyId`, `userName`, `emails`, `firstName`, `lastName`, `middleName`, `typeId`, `typeNode`, `isAdminSubUser`, `isReadOnly`, `avatarId`, `avatarUrl`, `emergencyContactInfo`, `phoneNumbers[]` (`id`, `legacyId`, `userId`, `typeId`, `countryCode`, `number`, `extension`, `notes`, `isEmergencyNumber`, `isPreferred`, `createdAt`, `updatedAt`).

### Announcements (`contentcreatorv2-us1.buildinglink.com`, `X-API-Key`)
- **`GET /announcements/active`** -> `200` (JSON array)
  - Item keys: `id`, `propertyId`, `createdByUserId`, `createdDateTime`, `updatedByUserId`, `updatedDateTime`, `status`, `isDeleted`, `emailSentDateTime`, `isEmailDistributed`, `isWebDistributed`, `body`, `startDate`, `endDate`, `emailSubject`, `webHTML`, `emailHTML`, `layoutName`, `layoutVariables`, `emailRecipientSelection`, `emailRecipients`, `senderEmail`, `senderName`, `emailScheduledDateTime`, `isHighPriority`.

### Front Desk Instructions (`frontdeskinstructions-us1.buildinglink.com`, `X-API-Key`)
- **`GET /instruction/sync?excludeReplacedExpired=true`** -> `200`
  - Top-level: `{"lastUpdatedDateTime": "...", "instructions": [...]}`
  - Item keys: `id`, `typeId`, `occupancyId`, `createdDateTime`, `startDate`, `expirationDate`, `createdByUserId`, `createdByUserName`, `text`, `description`, `status`, `parentId`, `isSignatureCopied`, `signatureAddedDate`, `signatureEnteredDate`, `extractedBarcodeText`, `photoBlob`, `signatureBlob`, `frontBlob`, `backBlob`, `faceBlob`.
- **`GET /instruction-type/sync?excludeReplacedExpired=true`** (from reference client; returns instruction type definitions).

### Calendar Events (`calendar-us1.buildinglink.com`, `X-API-Key`)
- **`GET /resident/events/filteredeventsrsvp`** -> `200` (JSON array; accepts optional `FromDateTime` and `ToDateTime` query params).

### Maintenance Requests (`maintenance-us1.buildinglink.com`, `X-API-Key`)
- **`POST /requests/get-all?extended=true&isBoardMemberSection=false`** -> `200`
  - JSON body:
    ```json
    {
      "filterBy": {
        "onHoldUntil": true,
        "onHoldIndefinitely": true,
        "includeClosedRequests": false,
        "includeDeactivatedUnits": false
      },
      "current": 1,
      "size": 50
    }
    ```
  - Response: `{"items": [...], "totalCount": <int>}`.

### Amenity Reservations (`api.buildinglink.com`, APIM key)
- **`GET /AmenityReservation/Resident/v1/GetAmenities()?$skip=0`** -> `200` (`{"value": [...]}`)
- **`GET /AmenityReservation/Resident/v1/GetReservations()`** -> `200` (`{"value": [...]}`)

### Legacy WCF Service (`www.buildinglink.com`)
- `GET /services/MobileLinkResident1_7.svc/rest/Buildings/{property_id}/V2/Contacts?format=json&t=1&l={user_id}` — Building contacts (documented in community clients).
- Delivery paths (`Deliveries`, `ClosedDeliveries`, `EventLog`, `V2/Deliveries`) on `MobileLinkResident1_7.svc` return `404`.

---

## 6. Web Portal & Micro-Frontend Architecture

- Resident dashboard lands at `https://<property>.buildinglink.com/resident-dashboard/startup`.
- `https://<property>.buildinglink.com/v2/tenant/Deliveries/Deliveries.aspx` redirects to `/v2/tenant/Deliveries/VueAppWrapper.aspx`, which embeds `<iframe src="/event-log/resident/open-deliveries">`.
- Frontend modules are loaded via SystemJS from `https://frontend-assets.buildinglink.com/orchestrator/import-map.production.json`, including:
  - `@buildinglink/js-auth-micro`
  - `@buildinglink/js-shared-config-micro`
  - `@buildinglink/vue-authentication`
  - `@buildinglink/vue-resident-dashboard`
  - `@buildinglink/vue-event-log`
  - `@buildinglink/vue-resident-directory`
  - `@buildinglink/vue-resident-passports`
  - `@buildinglink/vue-authorized-devices`
  - `@buildinglink/vue-firstservice-residential`

---

## 7. Additional Resident Modules Observed in `@buildinglink/ts-api-client`

The production `@buildinglink/vue-event-log` bundle includes generated client modules from `@buildinglink/ts-api-client` covering additional resident-scoped services (availability depends on property configuration):

- **Accounting / External Integrations (`externalintegrations-us1`):**
  - `GET /accounting/balances/resident`
  - `GET /accounting/resident/transactions`
- **Building Directory & Aware Sensors (`properties-us1` / `api.buildinglink.com/Properties/Resident/v1`):**
  - `GET /building-directory/resident/contacts/active`
  - `GET /building-directory/resident/messagelinks/active`
  - `GET /building-directory/resident/building-directory-property-location`
  - `POST /building-directory/resident/send-message-link-notification`
  - `GET /aware/resident/sensor-dashboards`
- **Bulletin Board (`bulletinboard-us1`):**
  - `POST /postings/search`, `/postings/search/v2`, `/postings/search/detailed`, `/postings/search/detailed/v2`
- **Unit Documents (`unitdocuments-us1`):**
  - `GET /resident-document`, `GET /resident-document/{documentId}`
- **Valet (`valet-us1`):**
  - `GET /car-requests/residentInfo`, `GET /car-requests/resident/history`, `POST /car-requests/resident`, `PATCH /car-requests/resident/cancel/{id}`
- **Dashboard (`api.buildinglink.com/Dashboard/Resident/v1`):**
  - `GET /GetAccountingSettings()`
- **Site Settings (`api.buildinglink.com/SiteSettings/Resident/v1`):**
  - `GET /BuildingImages`, `GET /BuildingSettings` *(requires non-iOS APIM key)*
- **Other resident client modules present in the bundle (paths not individually probed):**
  `AccessControl-AuthenticatedUser-v1`, `Amenities-Resident-v1`, `Beta-AuthenticatedUser-v1`, `Calendar-Resident-v2`, `ContentCreator-ResidentDashboard-v1`, `CustomFields-Resident-v1`, `FrontDeskInstructions-Resident-v1`/`v2`, `Insurance-Resident-v1`, `IntegrationTlj-Resident-v2`, `IntgConnect-Resident-v1`/`v2`, `IntgSalto-Resident-v2`, `Keylink-Resident-v1`/`v2`, `LanguageDropdown-AuthenticatedUser-v1`, `LibraryDocuments-Resident-v1`, `NotificationDispatcher-Resident-v1`, `ParkingPermits-Resident-v1`, `Payments-Resident-v1`/`v2`, `Permissions-AuthenticatedUser-v1`, `PetRegistry-Resident-v1`, `PurchaseOrders-Resident-v2`, `ResidentPassports-Resident-v1`, `SMS-AuthenticatedUser-v3`, `Survey-Resident-v1`, `Tipping-Resident-v1`, `VehicleManagement-Resident-v1`, `Violation-Resident-V1`.
