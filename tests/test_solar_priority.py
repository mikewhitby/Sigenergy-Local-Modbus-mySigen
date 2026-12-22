"""Exercise priority changes through the real client with a fake cloud."""
from __future__ import annotations

from copy import deepcopy
import unittest
from unittest.mock import Mock, patch

from test_api_login import _Response, api
from test_control import STATION, _Http, control
from test_settings import _Coordinator, _no_sleep


def profile(battery=False):
    def row(kind, rank):
        return {
            "loadsType": kind, "sgDeviceType": 4 if kind == 1 else None,
            "smartLoadsPath": None, "priority": rank, "isGroup": False,
            "priorityGroupList": [], "status": int(kind == 4),
        }

    return {
        "profileId": 11, "name": "Example", "note": "", "activeStatus": 1,
        "batteryGlobalActive": True, "batteryAutomationGroupVOList": [{"start": "04:00"}],
        "gridGlobalActive": False, "gridAutomationGroupVOList": [],
        "pvPriority": [row(4, 5), row(1 if battery else 3, 2), row(3 if battery else 1, 1)],
        "batteryDischargePriority": ["load"], "exportLimitation": True,
        "importLimitation": False, "maxExportLimitation": "3", "maxImportLimitation": "7",
        "powerLimit": "4", "chargeSOC": "90", "dischargeSOC": "15", "backupSOC": "10",
        "batteryMaxChargingPower": "5", "batteryMaxDischargingPower": "6",
        "peakShavingVO": {}, "packPreheatingInfoVO": {"preheatingMode": 1}, "isIndustry": False,
    }


def answer(data):
    return _Response(200, {"code": 0, "data": data})


MODE = {"currentMode": 9, "currentProfileId": 11}


class TestSolarPriority(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.object(api, "encrypt_password", return_value="ENC"))

    def setup_cloud(self, *responses):
        self.http = _Http([STATION, *[answer(data) for data in responses]])
        self.c = _Coordinator({})
        self.c.session = api.MySigenSession(self.http, "eu", "u@example.invalid", "p",
                                            write_session=self.http)
        self.c.publish_solar_priority = self.c.published.append
        self.c.read_settings_soon = Mock()

    def writes(self):
        return [body for method, _, body in self.http.requests if method != "GET"]

    async def change(self, option="battery_first", ems="off"):
        return await control.async_set_solar_priority(
            self.c, option=option, remote_ems=lambda: ems, sleep=_no_sleep
        )

    async def test_both_orders_preserve_other_fields(self):
        for battery, option in [(True, "battery_first"), (False, "grid_first")]:
            original, expected = profile(not battery), profile(battery)
            snapshot = deepcopy(original)
            self.setup_cloud(MODE, original, True, MODE, expected)
            self.assertEqual(await self.change(option), "confirmed")
            self.assertEqual(self.c.published, [option])
            self.assertEqual(original, snapshot)
            self.assertEqual(api.with_solar_priority(original, option), expected)
            body, = self.writes()
            self.assertEqual(self.http.requests[3][:2], ("PUT", "setting"))
            self.assertEqual(body.pop("stationId"), 42)
            self.assertEqual(body.pop("pvPriority"), [
                {key: row[key] for key in ("loadsType", "sgDeviceType", "smartLoadsPath", "priority")}
                for row in expected["pvPriority"][1:]
            ])
            self.assertEqual(body, {k: v for k, v in original.items() if k not in ("isIndustry", "pvPriority")})

    async def test_same_priority_only_reads(self):
        self.setup_cloud(MODE, profile(True))
        self.assertEqual(await self.change(), "confirmed")
        self.assertFalse(self.writes())

    async def test_unsupported_or_incomplete_profile(self):
        p = profile()
        for bad in (None, {}, {**p, "activeStatus": 0}, {**p, "profileId": 12},
                    {**p, "isIndustry": True}, {**p, "newSetting": 1},
                    {**p, "pvPriority": p["pvPriority"] + [p["pvPriority"][0]]},
                    {k: v for k, v in p.items() if k != "chargeSOC"}):
            self.setup_cloud(MODE, bad)
            with self.assertRaises(control.CommandRefused):
                await self.change()
            self.assertFalse(self.writes())

    async def test_unsupported_rows(self):
        for key, value in (("isGroup", True), ("sgDeviceType", 5), ("priority", True),
                           ("loadsType", 3), ("priorityGroupList", [{}]), ("smartLoadsPath", "a")):
            p = profile()
            p["pvPriority"][2][key] = value
            self.assertIsNone(api.solar_priority(p))

    async def test_guard_conditions(self):
        for mode, ems, option in [(0, "off", "battery_first"), (9, "on", "battery_first"),
                                  (9, None, "battery_first"), (9, "off", "invalid")]:
            self.setup_cloud({**MODE, "currentMode": mode}, profile())
            with self.assertRaises(control.CommandRefused):
                await self.change(option, ems)
            self.assertFalse(self.writes())

    async def test_other_field_changed(self):
        self.setup_cloud(MODE, profile(), True, MODE, {**profile(True), "chargeSOC": "80"})
        with self.assertRaisesRegex(control.CommandNotConfirmed, "Other energy"):
            await self.change()
        self.assertEqual(len(self.writes()), 1)
        self.c.read_settings_soon.assert_called_once()

    async def test_no_repeat_on_stale_readback(self):
        self.setup_cloud(MODE, profile(), True, MODE, profile(), MODE, profile())
        with self.assertRaises(control.CommandNotConfirmed):
            await self.change()
        self.assertEqual(len(self.writes()), 1)
