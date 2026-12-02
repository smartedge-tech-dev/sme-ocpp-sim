"""OCPP 2.0.1 payload fixtures: one minimal and one all-optional-fields payload per core message.

Plain dicts in wire form (camelCase, datetimes as UTC with milliseconds and Z), so that
``dump(parse(...))`` must give back exactly the same dict. Shared by the model tests and the
2.0.1 schema conformance test. Independent of ``v16_fixtures.py``.
"""

T1 = "2026-11-26T09:35:32.123Z"
T2 = "2026-11-27T00:00:00.000Z"

CUSTOM = {"vendorId": "com.example", "anything": {"nested": [1, None, "x"]}}
STATUS_INFO_FULL = {"customData": CUSTOM, "reasonCode": "R1", "additionalInfo": "more"}
HASH_DATA = {"hashAlgorithm": "SHA256", "issuerNameHash": "a" * 64, "issuerKeyHash": "b" * 64, "serialNumber": "1f"}

ID_TOKEN_MIN = {"idToken": "00123", "type": "ISO14443"}
ID_TOKEN_FULL = {
    "customData": CUSTOM,
    "additionalInfo": [{"customData": CUSTOM, "additionalIdToken": "ADD-1", "type": "Contract"}],
    "idToken": "04A1B2C3D4E5F6",
    "type": "ISO14443",
}

MESSAGE_CONTENT_FULL = {"customData": CUSTOM, "format": "UTF8", "language": "ja", "content": "Hello"}

ID_TOKEN_INFO_FULL = {
    "customData": CUSTOM,
    "status": "Accepted",
    "cacheExpiryDateTime": T2,
    "chargingPriority": 1,
    "language1": "en",
    "evseId": [1, 2],
    "groupIdToken": {"idToken": "GROUP01", "type": "Central"},
    "language2": "ja",
    "personalMessage": MESSAGE_CONTENT_FULL,
}

OCSP_FULL = {
    "customData": CUSTOM,
    "hashAlgorithm": "SHA256",
    "issuerNameHash": "a" * 64,
    "issuerKeyHash": "b" * 64,
    "serialNumber": "0123456789",
    "responderURL": "http://ocsp.example.com",
}

SAMPLED_VALUE_FULL = {
    "customData": CUSTOM,
    "value": 1234.5,
    "context": "Sample.Periodic",
    "measurand": "Energy.Active.Import.Register",
    "phase": "L1-N",
    "location": "Outlet",
    "signedMeterValue": {
        "customData": CUSTOM,
        "signedMeterData": "c2lnbmVk",
        "signingMethod": "ECDSA-secp256r1-SHA256",
        "encodingMethod": "OCMF",
        "publicKey": "cHVi",
    },
    "unitOfMeasure": {"customData": CUSTOM, "unit": "Wh", "multiplier": 0},
}

METER_VALUE_MIN = {"timestamp": T1, "sampledValue": [{"value": 0}]}  # integer JSON value for a number field
METER_VALUE_FULL = {"customData": CUSTOM, "timestamp": T1, "sampledValue": [SAMPLED_VALUE_FULL]}

TRANSACTION_EVENT_MIN = {
    "eventType": "Started",
    "timestamp": T1,
    "triggerReason": "CablePluggedIn",
    "seqNo": 0,
    "transactionInfo": {"transactionId": "0001"},
}

# --- M3 remote control -----------------------------------------------------------------------

CHARGING_PROFILE_MIN = {
    "id": 1,
    "stackLevel": 0,
    "chargingProfilePurpose": "TxProfile",
    "chargingProfileKind": "Relative",
    "chargingSchedule": [{"id": 1, "chargingRateUnit": "A",
                          "chargingSchedulePeriod": [{"startPeriod": 0, "limit": 16.0}]}],
}
CHARGING_PROFILE_FULL = {
    "customData": CUSTOM,
    "id": 7,
    "stackLevel": 2,
    "chargingProfilePurpose": "TxProfile",
    "chargingProfileKind": "Recurring",
    "recurrencyKind": "Daily",
    "validFrom": T1,
    "validTo": T2,
    "chargingSchedule": [{
        "customData": CUSTOM,
        "id": 3,
        "startSchedule": T1,
        "duration": 3600,
        "chargingRateUnit": "W",
        "chargingSchedulePeriod": [
            {"customData": CUSTOM, "startPeriod": 0, "limit": 7400.0, "numberPhases": 1, "phaseToUse": 1},
            {"startPeriod": 1800, "limit": 3700.5},
        ],
        "minChargingRate": 1380.0,
        "salesTariff": {
            "customData": CUSTOM,
            "id": 9,
            "salesTariffDescription": "Night tariff",
            "numEPriceLevels": 2,
            "salesTariffEntry": [{
                "customData": CUSTOM,
                "relativeTimeInterval": {"customData": CUSTOM, "start": 0, "duration": 1800},
                "ePriceLevel": 1,
                "consumptionCost": [{"customData": CUSTOM, "startValue": 0.0, "cost": [
                    {"customData": CUSTOM, "costKind": "RelativePricePercentage", "amount": 80,
                     "amountMultiplier": 0}]}],
            }],
        },
    }],
    "transactionId": "T" * 36,
}
EVSE_FULL = {"customData": CUSTOM, "id": 1, "connectorId": 1}
COMPONENT_FULL = {"customData": CUSTOM, "evse": EVSE_FULL, "name": "EVSE", "instance": "Main"}
VARIABLE_FULL = {"customData": CUSTOM, "name": "AvailabilityState", "instance": "Default"}
MESSAGE_INFO_MIN = {"id": 1, "priority": "NormalCycle", "message": {"format": "ASCII", "content": ""}}
MESSAGE_INFO_FULL = {"customData": CUSTOM, "display": COMPONENT_FULL, "id": 2, "priority": "AlwaysFront",
                     "state": "Charging", "startDateTime": T1, "endDateTime": T1, "transactionId": "t" * 36,
                     "message": MESSAGE_CONTENT_FULL}


FIXTURES: dict = {
    ("BootNotification", "request"): {
        "min": {"chargingStation": {"model": "SME-AC22", "vendorName": "SME"}, "reason": "PowerUp"},
        "full": {
            "customData": CUSTOM,
            "chargingStation": {
                "customData": CUSTOM,
                "serialNumber": "SN-0001",
                "model": "SME-AC22",
                "modem": {"customData": CUSTOM, "iccid": "8981100000000000000", "imsi": "440100000000000"},
                "vendorName": "SME",
                "firmwareVersion": "0.2.0",
            },
            "reason": "RemoteReset",
        },
    },
    ("BootNotification", "response"): {
        "min": {"currentTime": T1, "interval": 300, "status": "Accepted"},
        "full": {
            "customData": CUSTOM,
            "currentTime": T1,
            "interval": 0,
            "status": "Pending",
            "statusInfo": STATUS_INFO_FULL,
        },
    },
    ("Heartbeat", "request"): {"min": {}, "full": {"customData": CUSTOM}},
    ("Heartbeat", "response"): {
        "min": {"currentTime": T1},
        "full": {"customData": CUSTOM, "currentTime": T2},
    },
    ("StatusNotification", "request"): {
        "min": {"timestamp": T1, "connectorStatus": "Available", "evseId": 1, "connectorId": 1},
        "full": {
            "customData": CUSTOM,
            "timestamp": T1,
            "connectorStatus": "Occupied",
            "evseId": 2,
            "connectorId": 1,
        },
    },
    ("StatusNotification", "response"): {"min": {}, "full": {"customData": CUSTOM}},
    ("Authorize", "request"): {
        "min": {"idToken": ID_TOKEN_MIN},
        "full": {
            "customData": CUSTOM,
            "idToken": ID_TOKEN_FULL,
            "certificate": "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----",
            "iso15118CertificateHashData": [OCSP_FULL],
        },
    },
    ("Authorize", "response"): {
        "min": {"idTokenInfo": {"status": "Invalid"}},
        "full": {"customData": CUSTOM, "idTokenInfo": ID_TOKEN_INFO_FULL, "certificateStatus": "Accepted"},
    },
    ("TransactionEvent", "request"): {
        "min": TRANSACTION_EVENT_MIN,
        "full": {
            "customData": CUSTOM,
            "eventType": "Ended",
            "meterValue": [METER_VALUE_FULL, METER_VALUE_MIN],
            "timestamp": T2,
            "triggerReason": "StopAuthorized",
            "seqNo": 7,
            "offline": False,
            "numberOfPhasesUsed": 3,
            "cableMaxCurrent": 32,
            "reservationId": 5,
            "transactionInfo": {
                "customData": CUSTOM,
                "transactionId": "4f1c2b6e-0000-4000-8000-000000000001",
                "chargingState": "EVConnected",
                "timeSpentCharging": 3600,
                "stoppedReason": "Local",
                "remoteStartId": 42,
            },
            "evse": {"customData": CUSTOM, "id": 1, "connectorId": 1},
            "idToken": ID_TOKEN_FULL,
        },
    },
    ("TransactionEvent", "response"): {
        "min": {},
        "full": {
            "customData": CUSTOM,
            "totalCost": 12.5,
            "chargingPriority": -9,
            "idTokenInfo": ID_TOKEN_INFO_FULL,
            "updatedPersonalMessage": MESSAGE_CONTENT_FULL,
        },
    },
    ("MeterValues", "request"): {
        "min": {"evseId": 1, "meterValue": [METER_VALUE_MIN]},
        "full": {"customData": CUSTOM, "evseId": 0, "meterValue": [METER_VALUE_FULL]},
    },
    ("MeterValues", "response"): {"min": {}, "full": {"customData": CUSTOM}},
    ("DataTransfer", "request"): {
        "min": {"vendorId": "com.example"},
        "full": {
            "customData": CUSTOM,
            "messageId": "ping",
            "data": {"any": ["json", 1, None, True]},
            "vendorId": "com.example",
        },
    },
    ("DataTransfer", "response"): {
        "min": {"status": "UnknownVendorId"},
        "full": {"customData": CUSTOM, "status": "Accepted", "statusInfo": STATUS_INFO_FULL, "data": "pong"},
    },
    ("RequestStartTransaction", "request"): {
        "min": {"idToken": ID_TOKEN_MIN, "remoteStartId": 1},
        "profile": {"idToken": {"idToken": "R1", "type": "Central"}, "remoteStartId": 2,
                    "chargingProfile": CHARGING_PROFILE_MIN},
        "full": {"customData": CUSTOM, "evseId": 1, "groupIdToken": {"idToken": "GROUP01", "type": "Central"},
                 "idToken": ID_TOKEN_FULL, "remoteStartId": 42, "chargingProfile": CHARGING_PROFILE_FULL},
    },
    ("RequestStartTransaction", "response"): {
        "min": {"status": "Rejected"},
        "full": {"customData": CUSTOM, "status": "Accepted", "statusInfo": STATUS_INFO_FULL,
                 "transactionId": "T" * 36},
    },
    ("RequestStopTransaction", "request"): {
        "min": {"transactionId": "tx-1"},
        "full": {"customData": CUSTOM, "transactionId": "T" * 36},
    },
    ("RequestStopTransaction", "response"): {
        "min": {"status": "Accepted"},
        "full": {"customData": CUSTOM, "status": "Rejected", "statusInfo": STATUS_INFO_FULL},
    },
    ("UnlockConnector", "request"): {
        "min": {"evseId": 1, "connectorId": 1},
        "full": {"customData": CUSTOM, "evseId": 2, "connectorId": 1},
    },
    ("UnlockConnector", "response"): {
        "min": {"status": "Unlocked"},
        "full": {"customData": CUSTOM, "status": "OngoingAuthorizedTransaction", "statusInfo": STATUS_INFO_FULL},
    },
    ("Reset", "request"): {
        "min": {"type": "Immediate"},
        "full": {"customData": CUSTOM, "type": "OnIdle", "evseId": 1},
    },
    ("Reset", "response"): {
        "min": {"status": "Accepted"},
        "full": {"customData": CUSTOM, "status": "Scheduled", "statusInfo": STATUS_INFO_FULL},
    },
    ("ChangeAvailability", "request"): {
        "min": {"operationalStatus": "Inoperative"},
        "full": {"customData": CUSTOM, "evse": EVSE_FULL, "operationalStatus": "Operative"},
    },
    ("ChangeAvailability", "response"): {
        "min": {"status": "Accepted"},
        "full": {"customData": CUSTOM, "status": "Scheduled", "statusInfo": STATUS_INFO_FULL},
    },
    ("TriggerMessage", "request"): {
        "min": {"requestedMessage": "Heartbeat"},
        "full": {"customData": CUSTOM, "evse": EVSE_FULL, "requestedMessage": "StatusNotification"},
    },
    ("TriggerMessage", "response"): {
        "min": {"status": "NotImplemented"},
        "full": {"customData": CUSTOM, "status": "Accepted", "statusInfo": STATUS_INFO_FULL},
    },
    # M4 Device Model
    ("GetVariables", "request"): {
        "min": {"getVariableData": [{"component": {"name": "OCPPCommCtrlr"}, "variable": {"name": "HeartbeatInterval"}}]},
        "full": {"customData": CUSTOM, "getVariableData": [
            {"customData": CUSTOM, "attributeType": "Target", "component": COMPONENT_FULL, "variable": VARIABLE_FULL}]},
    },
    ("GetVariables", "response"): {
        "min": {"getVariableResult": [{"attributeStatus": "UnknownComponent", "component": {"name": "X"},
                                       "variable": {"name": "Y"}}]},
        "full": {"customData": CUSTOM, "getVariableResult": [
            {"customData": CUSTOM, "attributeStatusInfo": STATUS_INFO_FULL, "attributeStatus": "Accepted",
             "attributeType": "Actual", "attributeValue": "300", "component": COMPONENT_FULL,
             "variable": VARIABLE_FULL}]},
    },
    ("SetVariables", "request"): {
        "min": {"setVariableData": [{"attributeValue": "60", "component": {"name": "OCPPCommCtrlr"},
                                     "variable": {"name": "HeartbeatInterval"}}]},
        "full": {"customData": CUSTOM, "setVariableData": [
            {"customData": CUSTOM, "attributeType": "MaxSet", "attributeValue": "x", "component": COMPONENT_FULL,
             "variable": VARIABLE_FULL}]},
    },
    ("SetVariables", "response"): {
        "min": {"setVariableResult": [{"attributeStatus": "RebootRequired", "component": {"name": "X"},
                                       "variable": {"name": "Y"}}]},
        "full": {"customData": CUSTOM, "setVariableResult": [
            {"customData": CUSTOM, "attributeType": "Actual", "attributeStatus": "Rejected",
             "attributeStatusInfo": STATUS_INFO_FULL, "component": COMPONENT_FULL, "variable": VARIABLE_FULL}]},
    },
    ("GetBaseReport", "request"): {
        "min": {"requestId": 1, "reportBase": "FullInventory"},
        "full": {"customData": CUSTOM, "requestId": 2, "reportBase": "SummaryInventory"},
    },
    ("GetBaseReport", "response"): {
        "min": {"status": "Accepted"},
        "full": {"customData": CUSTOM, "status": "EmptyResultSet", "statusInfo": STATUS_INFO_FULL},
    },
    ("NotifyReport", "request"): {
        "min": {"requestId": 1, "generatedAt": T1, "seqNo": 0},
        "full": {"customData": CUSTOM, "requestId": 1, "generatedAt": T1, "tbc": True, "seqNo": 3, "reportData": [{
            "customData": CUSTOM, "component": COMPONENT_FULL, "variable": VARIABLE_FULL,
            "variableAttribute": [
                {"customData": CUSTOM, "type": "Actual", "value": "60", "mutability": "ReadWrite",
                 "persistent": True, "constant": False},
                {"type": "MaxSet"}, {"type": "MinSet"}, {"type": "Target"}],
            "variableCharacteristics": {"customData": CUSTOM, "unit": "s", "dataType": "integer", "minLimit": 0,
                                        "maxLimit": 86400.5, "valuesList": "a,b", "supportsMonitoring": False}}]},
    },
    ("NotifyReport", "response"): {
        "min": {},
        "full": {"customData": CUSTOM},
    },
    # --- M5 smart charging
    ("SetChargingProfile", "request"): {
        "min": {"evseId": 1, "chargingProfile": CHARGING_PROFILE_MIN},
        "full": {"customData": CUSTOM, "evseId": 0, "chargingProfile": CHARGING_PROFILE_FULL},
    },
    ("SetChargingProfile", "response"): {
        "min": {"status": "Accepted"},
        "full": {"customData": CUSTOM, "status": "Rejected", "statusInfo": STATUS_INFO_FULL},
    },
    ("ClearChargingProfile", "request"): {
        "min": {},
        "full": {"customData": CUSTOM, "chargingProfileId": 3, "chargingProfileCriteria": {
            "customData": CUSTOM, "evseId": 0, "chargingProfilePurpose": "ChargingStationMaxProfile",
            "stackLevel": 1}},
    },
    ("ClearChargingProfile", "response"): {
        "min": {"status": "Unknown"},
        "full": {"customData": CUSTOM, "status": "Accepted", "statusInfo": STATUS_INFO_FULL},
    },
    ("GetCompositeSchedule", "request"): {
        "min": {"duration": 60, "evseId": 0},
        "full": {"customData": CUSTOM, "duration": 3600, "chargingRateUnit": "A", "evseId": 2},
    },
    ("GetCompositeSchedule", "response"): {
        "min": {"status": "Rejected"},
        "full": {"customData": CUSTOM, "status": "Accepted", "statusInfo": STATUS_INFO_FULL, "schedule": {
            "customData": CUSTOM, "evseId": 1, "duration": 60, "scheduleStart": T1, "chargingRateUnit": "A",
            "chargingSchedulePeriod": [{"startPeriod": 0, "limit": 16.0, "numberPhases": 3},
                                       {"startPeriod": 30, "limit": 8, "numberPhases": 1, "phaseToUse": 2}]}},
    },
    ("GetChargingProfiles", "request"): {
        "min": {"requestId": 1, "chargingProfile": {}},
        "full": {"customData": CUSTOM, "requestId": 2, "evseId": 0, "chargingProfile": {
            "customData": CUSTOM, "chargingProfilePurpose": "TxDefaultProfile", "stackLevel": 0,
            "chargingProfileId": [1, 2], "chargingLimitSource": ["EMS", "Other", "SO", "CSO"]}},
    },
    ("GetChargingProfiles", "response"): {
        "min": {"status": "NoProfiles"},
        "full": {"customData": CUSTOM, "status": "Accepted", "statusInfo": STATUS_INFO_FULL},
    },
    ("ReportChargingProfiles", "request"): {
        "min": {"requestId": 1, "chargingLimitSource": "CSO", "evseId": 1, "chargingProfile": [CHARGING_PROFILE_MIN]},
        "full": {"customData": CUSTOM, "requestId": 1, "chargingLimitSource": "EMS", "tbc": True, "evseId": 0,
                 "chargingProfile": [CHARGING_PROFILE_FULL, CHARGING_PROFILE_MIN]},
    },
    ("ReportChargingProfiles", "response"): {
        "min": {},
        "full": {"customData": CUSTOM},
    },
    ("NotifyChargingLimit", "request"): {
        "min": {"chargingLimit": {"chargingLimitSource": "EMS"}},
        "full": {"customData": CUSTOM, "evseId": 1,
                 "chargingLimit": {"customData": CUSTOM, "chargingLimitSource": "SO", "isGridCritical": True},
                 "chargingSchedule": CHARGING_PROFILE_FULL["chargingSchedule"]},
    },
    ("NotifyChargingLimit", "response"): {
        "min": {},
        "full": {"customData": CUSTOM},
    },
    ("ClearedChargingLimit", "request"): {
        "min": {"chargingLimitSource": "EMS"},
        "full": {"customData": CUSTOM, "chargingLimitSource": "Other", "evseId": 2},
    },
    ("ClearedChargingLimit", "response"): {
        "min": {},
        "full": {"customData": CUSTOM},
    },
    ("LogStatusNotification", "request"): {
        "min": {"status": "Idle"},
        "full": {"customData": CUSTOM, "status": "Uploading", "requestId": 3},
    },
    ("LogStatusNotification", "response"): {
        "min": {},
        "full": {"customData": CUSTOM},
    },
    ("FirmwareStatusNotification", "request"): {
        "min": {"status": "Idle"},
        "full": {"customData": CUSTOM, "status": "Installed", "requestId": 4},
    },
    ("FirmwareStatusNotification", "response"): {
        "min": {},
        "full": {"customData": CUSTOM},
    },
    ("SendLocalList", "request"): {
        "min": {"versionNumber": 1, "updateType": "Full"},
        "full": {"customData": CUSTOM, "versionNumber": 7, "updateType": "Differential",
                 "localAuthorizationList": [{"idToken": ID_TOKEN_MIN},
                                            {"customData": CUSTOM, "idToken": ID_TOKEN_FULL,
                                             "idTokenInfo": ID_TOKEN_INFO_FULL}]},
    },
    ("SendLocalList", "response"): {
        "min": {"status": "Accepted"},
        "full": {"customData": CUSTOM, "status": "VersionMismatch", "statusInfo": STATUS_INFO_FULL},
    },
    ("GetLocalListVersion", "request"): {
        "min": {},
        "full": {"customData": CUSTOM},
    },
    ("GetLocalListVersion", "response"): {
        "min": {"versionNumber": 0},
        "full": {"customData": CUSTOM, "versionNumber": 12},
    },
    ("ClearCache", "request"): {
        "min": {},
        "full": {"customData": CUSTOM},
    },
    ("ClearCache", "response"): {
        "min": {"status": "Accepted"},
        "full": {"customData": CUSTOM, "status": "Rejected", "statusInfo": STATUS_INFO_FULL},
    },
    ("ReserveNow", "request"): {
        "min": {"id": 1, "expiryDateTime": T1, "idToken": ID_TOKEN_MIN},
        "full": {"customData": CUSTOM, "id": 2, "expiryDateTime": T1, "connectorType": "cType2",
                 "idToken": ID_TOKEN_FULL, "evseId": 1, "groupIdToken": ID_TOKEN_MIN},
    },
    ("ReserveNow", "response"): {
        "min": {"status": "Accepted"},
        "full": {"customData": CUSTOM, "status": "Occupied", "statusInfo": STATUS_INFO_FULL},
    },
    ("CancelReservation", "request"): {
        "min": {"reservationId": 1},
        "full": {"customData": CUSTOM, "reservationId": 2},
    },
    ("CancelReservation", "response"): {
        "min": {"status": "Accepted"},
        "full": {"customData": CUSTOM, "status": "Rejected", "statusInfo": STATUS_INFO_FULL},
    },
    ("ReservationStatusUpdate", "request"): {
        "min": {"reservationId": 1, "reservationUpdateStatus": "Expired"},
        "full": {"customData": CUSTOM, "reservationId": 2, "reservationUpdateStatus": "Removed"},
    },
    ("ReservationStatusUpdate", "response"): {
        "min": {},
        "full": {"customData": CUSTOM},
    },
    ("UpdateFirmware", "request"): {
        "min": {"requestId": 1, "firmware": {"location": "https://fw.example.com/fw.bin", "retrieveDateTime": T1}},
        "full": {"customData": CUSTOM, "retries": 2, "retryInterval": 30, "requestId": 2147483647,
                 "firmware": {"customData": CUSTOM, "location": "ftp://fw.example.com/fw.bin", "retrieveDateTime": T1,
                              "installDateTime": T1, "signingCertificate": "-----BEGIN CERTIFICATE-----",
                              "signature": "c2lnbmF0dXJl"}},
    },
    ("UpdateFirmware", "response"): {
        "min": {"status": "Accepted"},
        "full": {"customData": CUSTOM, "status": "AcceptedCanceled", "statusInfo": STATUS_INFO_FULL},
    },
    ("GetLog", "request"): {
        "min": {"log": {"remoteLocation": "https://logs.example.com/"}, "logType": "DiagnosticsLog", "requestId": 1},
        "full": {"customData": CUSTOM, "log": {"customData": CUSTOM, "remoteLocation": "ftp://logs.example.com/",
                                                "oldestTimestamp": T1, "latestTimestamp": T1},
                 "logType": "SecurityLog", "requestId": 7, "retries": 1, "retryInterval": 5},
    },
    ("GetLog", "response"): {
        "min": {"status": "Rejected"},
        "full": {"customData": CUSTOM, "status": "AcceptedCanceled", "statusInfo": STATUS_INFO_FULL,
                 "filename": "CS1_DiagnosticsLog_20261127T000000Z.log"},
    },
    # --- M8 security / certificate management
    ("SignCertificate", "request"): {
        "min": {"csr": "-----BEGIN CERTIFICATE REQUEST-----\nMIIB\n-----END CERTIFICATE REQUEST-----\n"},
        "full": {"customData": CUSTOM, "csr": "x" * 5500, "certificateType": "ChargingStationCertificate"},
    },
    ("SignCertificate", "response"): {
        "min": {"status": "Accepted"},
        "full": {"customData": CUSTOM, "status": "Rejected", "statusInfo": STATUS_INFO_FULL},
    },
    ("CertificateSigned", "request"): {
        "min": {"certificateChain": "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n"},
        "full": {"customData": CUSTOM, "certificateChain": "x" * 10000, "certificateType": "V2GCertificate"},
    },
    ("CertificateSigned", "response"): {
        "min": {"status": "Accepted"},
        "full": {"customData": CUSTOM, "status": "Rejected", "statusInfo": STATUS_INFO_FULL},
    },
    ("InstallCertificate", "request"): {
        "min": {"certificateType": "CSMSRootCertificate", "certificate": "PEM"},
        "full": {"customData": CUSTOM, "certificateType": "MORootCertificate", "certificate": "x" * 5500},
    },
    ("InstallCertificate", "response"): {
        "min": {"status": "Accepted"},
        "full": {"customData": CUSTOM, "status": "Failed", "statusInfo": STATUS_INFO_FULL},
    },
    ("DeleteCertificate", "request"): {
        "min": {"certificateHashData": HASH_DATA},
        "full": {"customData": CUSTOM, "certificateHashData": {**HASH_DATA, "customData": CUSTOM,
                                                               "hashAlgorithm": "SHA384"}},
    },
    ("DeleteCertificate", "response"): {
        "min": {"status": "NotFound"},
        "full": {"customData": CUSTOM, "status": "Failed", "statusInfo": STATUS_INFO_FULL},
    },
    ("GetInstalledCertificateIds", "request"): {
        "min": {},
        "full": {"customData": CUSTOM, "certificateType": ["CSMSRootCertificate", "V2GCertificateChain"]},
    },
    ("GetInstalledCertificateIds", "response"): {
        "min": {"status": "NotFound"},
        "full": {"customData": CUSTOM, "status": "Accepted", "statusInfo": STATUS_INFO_FULL,
                 "certificateHashDataChain": [
                     {"customData": CUSTOM, "certificateHashData": HASH_DATA, "certificateType": "V2GCertificateChain",
                      "childCertificateHashData": [HASH_DATA] * 4},
                     {"certificateHashData": HASH_DATA, "certificateType": "ManufacturerRootCertificate"}]},
    },
    ("SecurityEventNotification", "request"): {
        "min": {"type": "StartupOfTheDevice", "timestamp": T1},
        "full": {"customData": CUSTOM, "type": "InvalidCsmsCertificate", "timestamp": T1, "techInfo": "x" * 255},
    },
    ("SecurityEventNotification", "response"): {"min": {}, "full": {"customData": CUSTOM}},
    # --- v0.4 M3a functional blocks
    ("GetTransactionStatus", "request"): {"min": {}, "full": {"customData": CUSTOM, "transactionId": "t" * 36}},
    ("GetTransactionStatus", "response"): {
        "min": {"messagesInQueue": False},
        "full": {"customData": CUSTOM, "ongoingIndicator": True, "messagesInQueue": True},
    },
    ("GetReport", "request"): {
        "min": {"requestId": 1},
        "full": {"customData": CUSTOM, "requestId": 2, "componentCriteria": ["Active", "Available", "Enabled", "Problem"],
                 "componentVariable": [{"customData": CUSTOM, "component": COMPONENT_FULL, "variable": VARIABLE_FULL},
                                       {"component": {"name": "OCPPCommCtrlr"}}]},
    },
    ("GetReport", "response"): {
        "min": {"status": "EmptyResultSet"},
        "full": {"customData": CUSTOM, "status": "Accepted", "statusInfo": STATUS_INFO_FULL},
    },
    ("CostUpdated", "request"): {
        "min": {"totalCost": 0, "transactionId": "tx1"},
        "full": {"customData": CUSTOM, "totalCost": 12.34, "transactionId": "t" * 36},
    },
    ("CostUpdated", "response"): {"min": {}, "full": {"customData": CUSTOM}},
    ("SetNetworkProfile", "request"): {
        "min": {"configurationSlot": 2, "connectionData": {
            "ocppVersion": "OCPP20", "ocppTransport": "JSON", "ocppCsmsUrl": "wss://csms.example/ocpp",
            "messageTimeout": 30, "securityProfile": 2, "ocppInterface": "Wired0"}},
        "full": {"customData": CUSTOM, "configurationSlot": 3, "connectionData": {
            "customData": CUSTOM, "ocppVersion": "OCPP20", "ocppTransport": "JSON", "ocppCsmsUrl": "u" * 512,
            "messageTimeout": 30, "securityProfile": 3, "ocppInterface": "Wireless1",
            "apn": {"customData": CUSTOM, "apn": "a" * 512, "apnUserName": "u" * 20, "apnPassword": "p" * 20,
                    "simPin": 1234, "preferredNetwork": "n" * 6, "useOnlyPreferredNetwork": True,
                    "apnAuthentication": "AUTO"},
            "vpn": {"customData": CUSTOM, "server": "s" * 512, "user": "u" * 20, "group": "g" * 20,
                    "password": "p" * 20, "key": "k" * 255, "type": "IKEv2"}}},
    },
    ("SetNetworkProfile", "response"): {
        "min": {"status": "Failed"},
        "full": {"customData": CUSTOM, "status": "Rejected", "statusInfo": STATUS_INFO_FULL},
    },
    ("CustomerInformation", "request"): {
        "min": {"requestId": 1, "report": True, "clear": False},
        "full": {"customData": CUSTOM, "requestId": 2, "report": True, "clear": True, "idToken": ID_TOKEN_FULL,
                 "customerIdentifier": "c" * 64, "customerCertificate": {**HASH_DATA, "customData": CUSTOM}},
    },
    ("CustomerInformation", "response"): {
        "min": {"status": "Invalid"},
        "full": {"customData": CUSTOM, "status": "Accepted", "statusInfo": STATUS_INFO_FULL},
    },
    ("NotifyCustomerInformation", "request"): {
        "min": {"data": "", "seqNo": 0, "generatedAt": T1, "requestId": 1},
        "full": {"customData": CUSTOM, "data": "d" * 512, "tbc": True, "seqNo": 1, "generatedAt": T1, "requestId": 2},
    },
    ("NotifyCustomerInformation", "response"): {"min": {}, "full": {"customData": CUSTOM}},
    ("NotifyEvent", "request"): {
        "min": {"generatedAt": T1, "seqNo": 0, "eventData": [{
            "eventId": 1, "timestamp": T1, "trigger": "Delta", "actualValue": "true",
            "component": {"name": "ConnectorPlugRetentionLock"}, "variable": {"name": "Problem"},
            "eventNotificationType": "HardWiredNotification"}]},
        "full": {"customData": CUSTOM, "generatedAt": T1, "tbc": True, "seqNo": 2, "eventData": [{
            "customData": CUSTOM, "eventId": 2, "timestamp": T2, "trigger": "Periodic", "cause": 1,
            "actualValue": "v" * 2500, "techCode": "c" * 50, "techInfo": "i" * 500, "cleared": True,
            "transactionId": "t" * 36, "component": COMPONENT_FULL, "variableMonitoringId": 3,
            "eventNotificationType": "CustomMonitor", "variable": VARIABLE_FULL}]},
    },
    ("NotifyEvent", "response"): {"min": {}, "full": {"customData": CUSTOM}},
    # v0.4 display messages
    ("SetDisplayMessage", "request"): {
        "min": {"message": MESSAGE_INFO_MIN},
        "full": {"customData": CUSTOM, "message": MESSAGE_INFO_FULL},
    },
    ("SetDisplayMessage", "response"): {
        "min": {"status": "NotSupportedState"},
        "full": {"customData": CUSTOM, "status": "UnknownTransaction", "statusInfo": STATUS_INFO_FULL},
    },
    ("GetDisplayMessages", "request"): {
        "min": {"requestId": 1},
        "full": {"customData": CUSTOM, "id": [1, 2], "requestId": 2, "priority": "InFront", "state": "Idle"},
    },
    ("GetDisplayMessages", "response"): {
        "min": {"status": "Unknown"},
        "full": {"customData": CUSTOM, "status": "Accepted", "statusInfo": STATUS_INFO_FULL},
    },
    ("NotifyDisplayMessages", "request"): {
        "min": {"requestId": 1},
        "full": {"customData": CUSTOM, "messageInfo": [MESSAGE_INFO_MIN, MESSAGE_INFO_FULL], "requestId": 2,
                 "tbc": True},
    },
    ("NotifyDisplayMessages", "response"): {"min": {}, "full": {"customData": CUSTOM}},
    ("ClearDisplayMessage", "request"): {"min": {"id": 1}, "full": {"customData": CUSTOM, "id": 2}},
    ("ClearDisplayMessage", "response"): {
        "min": {"status": "Unknown"},
        "full": {"customData": CUSTOM, "status": "Accepted", "statusInfo": STATUS_INFO_FULL},
    },
    # v0.4 publish firmware
    ("PublishFirmware", "request"): {
        "min": {"location": "", "checksum": "", "requestId": 1},
        "full": {"customData": CUSTOM, "location": "l" * 512, "retries": 2, "checksum": "c" * 32, "requestId": 2,
                 "retryInterval": 30},
    },
    ("PublishFirmware", "response"): {
        "min": {"status": "Rejected"},
        "full": {"customData": CUSTOM, "status": "Accepted", "statusInfo": STATUS_INFO_FULL},
    },
    ("PublishFirmwareStatusNotification", "request"): {
        "min": {"status": "Idle"},
        "full": {"customData": CUSTOM, "status": "Published", "location": ["l" * 512, "ftp://x"], "requestId": 3},
    },
    ("PublishFirmwareStatusNotification", "response"): {"min": {}, "full": {"customData": CUSTOM}},
    ("UnpublishFirmware", "request"): {"min": {"checksum": ""}, "full": {"customData": CUSTOM, "checksum": "c" * 32}},
    ("UnpublishFirmware", "response"): {"min": {"status": "NoFirmware"},
                                        "full": {"customData": CUSTOM, "status": "DownloadOngoing"}},
    # v0.4 variable monitoring
    ("SetVariableMonitoring", "request"): {
        "min": {"setMonitoringData": [{"value": 1, "type": "Delta", "severity": 8, "component": {"name": "EVSE"},
                                       "variable": {"name": "AvailabilityState"}}]},
        "full": {"customData": CUSTOM, "setMonitoringData": [
            {"customData": CUSTOM, "id": 3, "transaction": True, "value": 1.5, "type": "UpperThreshold",
             "severity": 0, "component": COMPONENT_FULL, "variable": VARIABLE_FULL}]},
    },
    ("SetVariableMonitoring", "response"): {
        "min": {"setMonitoringResult": [{"status": "Duplicate", "type": "Periodic", "severity": 9,
                                         "component": {"name": "EVSE"}, "variable": {"name": "Power"}}]},
        "full": {"customData": CUSTOM, "setMonitoringResult": [
            {"customData": CUSTOM, "id": 3, "statusInfo": STATUS_INFO_FULL, "status": "Accepted",
             "type": "PeriodicClockAligned", "component": COMPONENT_FULL, "variable": VARIABLE_FULL,
             "severity": 1}]},
    },
    ("GetMonitoringReport", "request"): {
        "min": {"requestId": 1},
        "full": {"customData": CUSTOM, "componentVariable": [{"customData": CUSTOM, "component": COMPONENT_FULL,
                                                              "variable": VARIABLE_FULL}],
                 "requestId": 2, "monitoringCriteria": ["ThresholdMonitoring", "DeltaMonitoring",
                                                        "PeriodicMonitoring"]},
    },
    ("GetMonitoringReport", "response"): {
        "min": {"status": "EmptyResultSet"},
        "full": {"customData": CUSTOM, "status": "Accepted", "statusInfo": STATUS_INFO_FULL},
    },
    ("NotifyMonitoringReport", "request"): {
        "min": {"requestId": 1, "seqNo": 0, "generatedAt": "2026-01-01T00:00:00.000Z"},
        "full": {"customData": CUSTOM, "monitor": [{"customData": CUSTOM, "component": COMPONENT_FULL,
                                                    "variable": VARIABLE_FULL, "variableMonitoring": [
                                                        {"customData": CUSTOM, "id": 1, "transaction": False,
                                                         "value": 1, "type": "LowerThreshold", "severity": 2}]}],
                 "requestId": 2, "tbc": True, "seqNo": 1, "generatedAt": "2026-01-01T00:00:00.000Z"},
    },
    ("NotifyMonitoringReport", "response"): {"min": {}, "full": {"customData": CUSTOM}},
    ("ClearVariableMonitoring", "request"): {"min": {"id": [1]}, "full": {"customData": CUSTOM, "id": [1, 2]}},
    ("ClearVariableMonitoring", "response"): {
        "min": {"clearMonitoringResult": [{"status": "NotFound", "id": 1}]},
        "full": {"customData": CUSTOM, "clearMonitoringResult": [
            {"customData": CUSTOM, "status": "Rejected", "id": 1, "statusInfo": STATUS_INFO_FULL}]},
    },
    ("SetMonitoringBase", "request"): {"min": {"monitoringBase": "All"},
                                       "full": {"customData": CUSTOM, "monitoringBase": "HardWiredOnly"}},
    ("SetMonitoringBase", "response"): {
        "min": {"status": "NotSupported"},
        "full": {"customData": CUSTOM, "status": "Accepted", "statusInfo": STATUS_INFO_FULL},
    },
    ("SetMonitoringLevel", "request"): {"min": {"severity": 4}, "full": {"customData": CUSTOM, "severity": 9}},
    ("SetMonitoringLevel", "response"): {
        "min": {"status": "Rejected"},
        "full": {"customData": CUSTOM, "status": "Accepted", "statusInfo": STATUS_INFO_FULL},
    },
    ("GetCertificateStatus", "request"): {
        "min": {"ocspRequestData": {"hashAlgorithm": "SHA256", "issuerNameHash": "a" * 64, "issuerKeyHash": "b" * 64, "serialNumber": "1", "responderURL": "http://127.0.0.1/ocsp"}},
        "full": {"customData": CUSTOM, "ocspRequestData": {"customData": CUSTOM, **{"hashAlgorithm": "SHA256", "issuerNameHash": "a" * 64, "issuerKeyHash": "b" * 64, "serialNumber": "1", "responderURL": "http://127.0.0.1/ocsp"}}},
    },
    ("GetCertificateStatus", "response"): {
        "min": {"status": "Failed"},
        "full": {"customData": CUSTOM, "status": "Accepted", "statusInfo": STATUS_INFO_FULL, "ocspResult": "MAo="},
    },
}
