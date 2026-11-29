"""OCPP 1.6J payload fixtures: one minimal and one all-optional-fields payload per message.

Plain dicts in wire form (camelCase, datetimes as UTC with milliseconds and Z), so that
``dump(parse(...))`` must give back exactly the same dict. Shared by the model tests and
the OCA schema conformance test.
"""

T1 = "2026-11-26T09:35:32.123Z"
T2 = "2026-11-27T00:00:00.000Z"

HASH_DATA = {"hashAlgorithm": "SHA256", "issuerNameHash": "a" * 64, "issuerKeyHash": "b" * 64, "serialNumber": "1f"}

ID_TAG_INFO_FULL = {"status": "Accepted", "expiryDate": T2, "parentIdTag": "PARENT01"}

SAMPLED_VALUE_FULL = {
    "value": "1234.5",
    "context": "Sample.Periodic",
    "format": "Raw",
    "measurand": "Energy.Active.Import.Register",
    "phase": "L1-N",
    "location": "Outlet",
    "unit": "Wh",
}

SCHEDULE_FULL = {
    "duration": 3600,
    "startSchedule": T1,
    "chargingRateUnit": "W",
    "chargingSchedulePeriod": [
        {"startPeriod": 0, "limit": 11000.0, "numberPhases": 3},
        {"startPeriod": 1800, "limit": 7400},  # integer JSON value for a number field
    ],
    "minChargingRate": 1000.0,
}

SCHEDULE_MIN = {
    "chargingRateUnit": "A",
    "chargingSchedulePeriod": [{"startPeriod": 0, "limit": 16.0}],
}

PROFILE_FULL = {
    "chargingProfileId": 7,
    "transactionId": 42,
    "stackLevel": 1,
    "chargingProfilePurpose": "TxProfile",
    "chargingProfileKind": "Recurring",
    "recurrencyKind": "Daily",
    "validFrom": T1,
    "validTo": T2,
    "chargingSchedule": SCHEDULE_FULL,
}

PROFILE_MIN = {
    "chargingProfileId": 1,
    "stackLevel": 0,
    "chargingProfilePurpose": "TxDefaultProfile",
    "chargingProfileKind": "Absolute",
    "chargingSchedule": SCHEDULE_MIN,
}

# (action, kind) -> {"minimal": payload, "full": payload}
FIXTURES: dict[tuple[str, str], dict[str, dict]] = {
    ("BootNotification", "request"): {
        "minimal": {"chargePointVendor": "SME", "chargePointModel": "OCPPSim"},
        "full": {
            "chargePointVendor": "SME",
            "chargePointModel": "OCPPSim",
            "chargePointSerialNumber": "CP-0001",
            "chargeBoxSerialNumber": "CB-0001",
            "firmwareVersion": "0.1.0",
            "iccid": "8981100000000000000",
            "imsi": "440100000000000",
            "meterType": "SimMeter",
            "meterSerialNumber": "M-0001",
        },
    },
    ("BootNotification", "response"): {
        "minimal": {"status": "Accepted", "currentTime": T1, "interval": 300},
        "full": {"status": "Pending", "currentTime": T1, "interval": 0},
    },
    ("Heartbeat", "request"): {"minimal": {}, "full": {}},
    ("Heartbeat", "response"): {
        "minimal": {"currentTime": T1},
        "full": {"currentTime": T2},
    },
    ("StatusNotification", "request"): {
        "minimal": {"connectorId": 0, "errorCode": "NoError", "status": "Available"},
        "full": {
            "connectorId": 1,
            "errorCode": "OtherError",
            "info": "info text",
            "status": "Faulted",
            "timestamp": T1,
            "vendorId": "com.example",
            "vendorErrorCode": "E42",
        },
    },
    ("StatusNotification", "response"): {"minimal": {}, "full": {}},
    ("Authorize", "request"): {
        "minimal": {"idTag": "00123"},
        "full": {"idTag": "ABCDEFGHIJ0123456789"},
    },
    ("Authorize", "response"): {
        "minimal": {"idTagInfo": {"status": "Invalid"}},
        "full": {"idTagInfo": ID_TAG_INFO_FULL},
    },
    ("StartTransaction", "request"): {
        "minimal": {"connectorId": 1, "idTag": "00123", "meterStart": 0, "timestamp": T1},
        "full": {
            "connectorId": 1,
            "idTag": "00123",
            "meterStart": 1000,
            "reservationId": 5,
            "timestamp": T1,
        },
    },
    ("StartTransaction", "response"): {
        "minimal": {"idTagInfo": {"status": "Accepted"}, "transactionId": 42},
        "full": {"idTagInfo": ID_TAG_INFO_FULL, "transactionId": 42},
    },
    ("StopTransaction", "request"): {
        "minimal": {"transactionId": 42, "timestamp": T2, "meterStop": 2000},
        "full": {
            "idTag": "00123",
            "meterStop": 2000,
            "timestamp": T2,
            "transactionId": 42,
            "reason": "EVDisconnected",
            "transactionData": [
                {"timestamp": T1, "sampledValue": [SAMPLED_VALUE_FULL]},
                {"timestamp": T2, "sampledValue": [{"value": "2000"}]},
            ],
        },
    },
    ("StopTransaction", "response"): {
        "minimal": {},
        "full": {"idTagInfo": ID_TAG_INFO_FULL},
    },
    ("MeterValues", "request"): {
        "minimal": {
            "connectorId": 1,
            "meterValue": [{"timestamp": T1, "sampledValue": [{"value": "0"}]}],
        },
        "full": {
            "connectorId": 1,
            "transactionId": 42,
            "meterValue": [
                {
                    "timestamp": T1,
                    "sampledValue": [
                        SAMPLED_VALUE_FULL,
                        {"value": "50.0", "measurand": "Frequency"},
                    ],
                }
            ],
        },
    },
    ("MeterValues", "response"): {"minimal": {}, "full": {}},
    ("DataTransfer", "request"): {
        "minimal": {"vendorId": "com.example"},
        "full": {"vendorId": "com.example", "messageId": "Ping", "data": '{"a": 1}'},
    },
    ("DataTransfer", "response"): {
        "minimal": {"status": "UnknownVendorId"},
        "full": {"status": "Accepted", "data": "pong"},
    },
    ("RemoteStartTransaction", "request"): {
        "minimal": {"idTag": "00123"},
        "full": {"connectorId": 1, "idTag": "00123", "chargingProfile": PROFILE_FULL},
    },
    ("RemoteStartTransaction", "response"): {
        "minimal": {"status": "Accepted"},
        "full": {"status": "Rejected"},
    },
    ("RemoteStopTransaction", "request"): {
        "minimal": {"transactionId": 42},
        "full": {"transactionId": 43},
    },
    ("RemoteStopTransaction", "response"): {
        "minimal": {"status": "Accepted"},
        "full": {"status": "Rejected"},
    },
    ("GetConfiguration", "request"): {
        "minimal": {},
        "full": {"key": ["HeartbeatInterval", "MeterValueSampleInterval"]},
    },
    ("GetConfiguration", "response"): {
        "minimal": {},
        "full": {
            "configurationKey": [
                {"key": "HeartbeatInterval", "readonly": False, "value": "300"},
                {"key": "NumberOfConnectors", "readonly": True},
            ],
            "unknownKey": ["FooBar"],
        },
    },
    ("ChangeConfiguration", "request"): {
        "minimal": {"key": "HeartbeatInterval", "value": "60"},
        "full": {"key": "MeterValuesSampledData", "value": "Energy.Active.Import.Register"},
    },
    ("ChangeConfiguration", "response"): {
        "minimal": {"status": "Accepted"},
        "full": {"status": "RebootRequired"},
    },
    ("Reset", "request"): {"minimal": {"type": "Soft"}, "full": {"type": "Hard"}},
    ("Reset", "response"): {"minimal": {"status": "Accepted"}, "full": {"status": "Rejected"}},
    ("TriggerMessage", "request"): {
        "minimal": {"requestedMessage": "Heartbeat"},
        "full": {"requestedMessage": "StatusNotification", "connectorId": 1},
    },
    ("TriggerMessage", "response"): {
        "minimal": {"status": "Accepted"},
        "full": {"status": "NotImplemented"},
    },
    ("UnlockConnector", "request"): {
        "minimal": {"connectorId": 1},
        "full": {"connectorId": 2},
    },
    ("UnlockConnector", "response"): {
        "minimal": {"status": "Unlocked"},
        "full": {"status": "NotSupported"},
    },
    ("ChangeAvailability", "request"): {
        "minimal": {"connectorId": 0, "type": "Inoperative"},
        "full": {"connectorId": 1, "type": "Operative"},
    },
    ("ChangeAvailability", "response"): {
        "minimal": {"status": "Accepted"},
        "full": {"status": "Scheduled"},
    },
    ("SetChargingProfile", "request"): {
        "minimal": {"connectorId": 0, "csChargingProfiles": PROFILE_MIN},
        "full": {"connectorId": 1, "csChargingProfiles": PROFILE_FULL},
    },
    ("SetChargingProfile", "response"): {
        "minimal": {"status": "Accepted"},
        "full": {"status": "NotSupported"},
    },
    ("ClearChargingProfile", "request"): {
        "minimal": {},
        "full": {
            "id": 7,
            "connectorId": 1,
            "chargingProfilePurpose": "ChargePointMaxProfile",
            "stackLevel": 0,
        },
    },
    ("ClearChargingProfile", "response"): {
        "minimal": {"status": "Unknown"},
        "full": {"status": "Accepted"},
    },
    ("GetCompositeSchedule", "request"): {
        "minimal": {"connectorId": 0, "duration": 86400},
        "full": {"connectorId": 1, "duration": 3600, "chargingRateUnit": "W"},
    },
    ("GetCompositeSchedule", "response"): {
        "minimal": {"status": "Rejected"},
        "full": {
            "status": "Accepted",
            "connectorId": 1,
            "scheduleStart": T1,
            "chargingSchedule": SCHEDULE_FULL,
        },
    },
    ("SendLocalList", "request"): {
        "minimal": {"listVersion": 1, "updateType": "Full"},
        "full": {
            "listVersion": 7,
            "updateType": "Differential",
            "localAuthorizationList": [
                {"idTag": "00TAG1"},
                {"idTag": "TAG2", "idTagInfo": {"status": "Blocked", "expiryDate": T1, "parentIdTag": "P1"}},
            ],
        },
    },
    ("SendLocalList", "response"): {
        "minimal": {"status": "Accepted"},
        "full": {"status": "VersionMismatch"},
    },
    ("GetLocalListVersion", "request"): {"minimal": {}, "full": {}},
    ("GetLocalListVersion", "response"): {
        "minimal": {"listVersion": 0},
        "full": {"listVersion": -1},
    },
    ("ClearCache", "request"): {"minimal": {}, "full": {}},
    ("ClearCache", "response"): {
        "minimal": {"status": "Accepted"},
        "full": {"status": "Rejected"},
    },
    ("ReserveNow", "request"): {
        "minimal": {"connectorId": 0, "expiryDate": T1, "idTag": "TAG1", "reservationId": 1},
        "full": {"connectorId": 2, "expiryDate": T1, "idTag": "TAG1", "parentIdTag": "P1", "reservationId": 9},
    },
    ("ReserveNow", "response"): {
        "minimal": {"status": "Accepted"},
        "full": {"status": "Occupied"},
    },
    ("CancelReservation", "request"): {
        "minimal": {"reservationId": 1},
        "full": {"reservationId": 2147483647},
    },
    ("CancelReservation", "response"): {
        "minimal": {"status": "Accepted"},
        "full": {"status": "Rejected"},
    },
    ("UpdateFirmware", "request"): {
        "minimal": {"location": "https://fw.example.com/fw.bin", "retrieveDate": T1},
        "full": {"location": "ftp://fw.example.com/fw.bin", "retries": 3, "retrieveDate": T1, "retryInterval": 30},
    },
    ("UpdateFirmware", "response"): {"minimal": {}, "full": {}},
    ("GetDiagnostics", "request"): {
        "minimal": {"location": "ftp://logs.example.com/"},
        "full": {"location": "https://logs.example.com/up", "retries": 2, "retryInterval": 10,
                 "startTime": T1, "stopTime": T1},
    },
    ("GetDiagnostics", "response"): {
        "minimal": {},
        "full": {"fileName": "CP1-diagnostics-20261127T000000Z.log"},
    },
    ("FirmwareStatusNotification", "request"): {
        "minimal": {"status": "Idle"},
        "full": {"status": "InstallationFailed"},
    },
    ("FirmwareStatusNotification", "response"): {"minimal": {}, "full": {}},
    ("DiagnosticsStatusNotification", "request"): {
        "minimal": {"status": "Uploading"},
        "full": {"status": "UploadFailed"},
    },
    ("DiagnosticsStatusNotification", "response"): {"minimal": {}, "full": {}},
    # --- Security Whitepaper (M8; schemas from the ``ocpp`` library's 1.6 set)
    ("SignCertificate", "request"): {
        "minimal": {"csr": "-----BEGIN CERTIFICATE REQUEST-----\nMIIB\n-----END CERTIFICATE REQUEST-----\n"},
        "full": {"csr": "x" * 5500},
    },
    ("SignCertificate", "response"): {"minimal": {"status": "Accepted"}, "full": {"status": "Rejected"}},
    ("CertificateSigned", "request"): {
        "minimal": {"certificateChain": "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n"},
        "full": {"certificateChain": "x" * 10000},
    },
    ("CertificateSigned", "response"): {"minimal": {"status": "Accepted"}, "full": {"status": "Rejected"}},
    ("InstallCertificate", "request"): {
        "minimal": {"certificateType": "CentralSystemRootCertificate", "certificate": "PEM"},
        "full": {"certificateType": "ManufacturerRootCertificate", "certificate": "x" * 5500},
    },
    ("InstallCertificate", "response"): {"minimal": {"status": "Accepted"}, "full": {"status": "Failed"}},
    ("DeleteCertificate", "request"): {
        "minimal": {"certificateHashData": HASH_DATA},
        "full": {"certificateHashData": {**HASH_DATA, "hashAlgorithm": "SHA512", "serialNumber": "f" * 40}},
    },
    ("DeleteCertificate", "response"): {"minimal": {"status": "Accepted"}, "full": {"status": "NotFound"}},
    ("GetInstalledCertificateIds", "request"): {
        "minimal": {"certificateType": "CentralSystemRootCertificate"},
        "full": {"certificateType": "ManufacturerRootCertificate"},
    },
    ("GetInstalledCertificateIds", "response"): {
        "minimal": {"status": "NotFound"},
        "full": {"certificateHashData": [HASH_DATA, {**HASH_DATA, "serialNumber": "2"}], "status": "Accepted"},
    },
    ("SecurityEventNotification", "request"): {
        "minimal": {"type": "StartupOfTheDevice", "timestamp": T1},
        "full": {"type": "InvalidCentralSystemCertificate", "timestamp": T1, "techInfo": "x" * 255},
    },
    ("SecurityEventNotification", "response"): {"minimal": {}, "full": {}},
    ("ExtendedTriggerMessage", "request"): {
        "minimal": {"requestedMessage": "SignChargePointCertificate"},
        "full": {"requestedMessage": "LogStatusNotification", "connectorId": 1},
    },
    ("ExtendedTriggerMessage", "response"): {"minimal": {"status": "Accepted"}, "full": {"status": "NotImplemented"}},
    # v0.4: secure firmware update / log upload
    ("GetLog", "request"): {
        "minimal": {"log": {"remoteLocation": "ftp://x/"}, "logType": "SecurityLog", "requestId": 1},
        "full": {"log": {"remoteLocation": "f" * 512, "oldestTimestamp": T1, "latestTimestamp": T1},
                 "logType": "DiagnosticsLog", "requestId": 2, "retries": 1, "retryInterval": 5},
    },
    ("GetLog", "response"): {"minimal": {"status": "Rejected"},
                             "full": {"status": "AcceptedCanceled", "filename": "n" * 255}},
    ("LogStatusNotification", "request"): {"minimal": {"status": "Idle"},
                                           "full": {"status": "UploadFailure", "requestId": 3}},
    ("LogStatusNotification", "response"): {"minimal": {}, "full": {}},
    ("SignedUpdateFirmware", "request"): {
        "minimal": {"requestId": 1, "firmware": {"location": "ftp://x/fw", "retrieveDateTime": T1,
                                                 "signingCertificate": "c", "signature": "s"}},
        "full": {"retries": 2, "retryInterval": 30, "requestId": 2,
                 "firmware": {"location": "l" * 512, "retrieveDateTime": T1, "installDateTime": T1,
                              "signingCertificate": "c" * 5500, "signature": "s" * 800}},
    },
    ("SignedUpdateFirmware", "response"): {"minimal": {"status": "Accepted"},
                                           "full": {"status": "RevokedCertificate"}},
    ("SignedFirmwareStatusNotification", "request"): {"minimal": {"status": "Idle"},
                                                      "full": {"status": "InvalidSignature", "requestId": 4}},
    ("SignedFirmwareStatusNotification", "response"): {"minimal": {}, "full": {}},
}
