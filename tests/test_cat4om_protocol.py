import json
import queue
import unittest
from unittest.mock import patch

from cat4om_protocol import CAT4OMController, CAT4OMError


class FakeWebSocket:
    def __init__(self, welcome):
        self.messages = queue.Queue()
        self.messages.put(json.dumps(welcome))
        self.sent = []

    def send(self, payload):
        request = json.loads(payload)
        self.sent.append(request)
        if request.get("type") == "request":
            result = {"role": "master"} if request["action"] == "getOwnership" else None
            self.messages.put(json.dumps({
                "type": "response",
                "id": request["id"],
                "success": True,
                "result": result,
            }))

    def recv(self):
        return self.messages.get(timeout=2)

    def settimeout(self, _timeout):
        pass

    def close(self):
        self.messages.put(None)


def welcome(role="slave", radio_id="ic7400"):
    return {
        "type": "welcome",
        "endpoint": "control",
        "protocolVersion": "1.0.0",
        "clientId": "client-1",
        "role": role,
        "radios": [{
            "radioId": radio_id,
            "radioName": "IC-7400",
            "connectionStatus": "connected",
            "activeVfo": "A",
            "availableVfos": ["A", "B"],
            "availableCommands": ["SetFrequency", "SetMode", "SetVfo", "Tune"],
            "vfos": {
                "A": {"frequency": 14074000, "mode": "USB"},
                "B": {"frequency": 7100000, "mode": "LSB"},
            },
            "metering": {"signalDbm": -73},
        }],
    }


class CAT4OMControllerTests(unittest.TestCase):
    def test_reads_radio_state_and_meter_from_control_welcome(self):
        ws = FakeWebSocket(welcome())
        with patch("cat4om_protocol.websocket.create_connection", return_value=ws):
            controller = CAT4OMController("127.0.0.1", 17301)
        try:
            self.assertEqual(controller.radio_id, "ic7400")
            self.assertEqual(controller.get_frequency(), 14074000)
            self.assertEqual(controller.get_mode_and_filter(), ("USB", None))
            self.assertEqual(controller.get_smeter(), 120)
        finally:
            controller.close()

    def test_radio_state_is_returned_as_an_independent_snapshot(self):
        ws = FakeWebSocket(welcome())
        with patch("cat4om_protocol.websocket.create_connection", return_value=ws):
            controller = CAT4OMController("127.0.0.1", 17301)
        try:
            snapshot = controller._radio_state()
            snapshot["vfos"]["A"]["frequency"] = 1
            self.assertEqual(controller.get_frequency(), 14074000)
        finally:
            controller.close()

    def test_writes_request_ownership_before_changing_frequency(self):
        ws = FakeWebSocket(welcome())
        with patch("cat4om_protocol.websocket.create_connection", return_value=ws):
            controller = CAT4OMController("127.0.0.1", 17301)
        try:
            controller.set_frequency(14075000)
            actions = [
                message.get("action")
                for message in ws.sent
                if message.get("type") == "request"
            ]
            self.assertEqual(actions, ["getOwnership", "setFrequency"])
            self.assertEqual(
                ws.sent[-1]["params"], {"frequency": 14075000}
            )
        finally:
            controller.close()

    def test_selects_second_vfo_and_maps_digital_mode(self):
        ws = FakeWebSocket(welcome(role="master"))
        with patch("cat4om_protocol.websocket.create_connection", return_value=ws):
            controller = CAT4OMController("localhost", 17301)
        try:
            self.assertTrue(controller.select_vfo("B"))
            self.assertEqual(controller.get_frequency(), 7100000)
            controller.set_mode_and_filter("USB-D", "FIL1")
            requests = [
                message
                for message in ws.sent
                if message.get("type") == "request"
            ]
            self.assertEqual(requests[0]["action"], "setVfo")
            self.assertEqual(requests[0]["params"], {"vfo": "B"})
            self.assertEqual(requests[1]["action"], "setMode")
            self.assertEqual(requests[1]["params"], {"mode": "DATA-USB"})
        finally:
            controller.close()

    def test_rejects_management_endpoint_as_radio_group_endpoint(self):
        ws = FakeWebSocket({
            "type": "managementWelcome",
            "endpoint": "management",
            "clientId": "management-1",
        })
        with patch("cat4om_protocol.websocket.create_connection", return_value=ws):
            with self.assertRaisesRegex(CAT4OMError, "porta Control"):
                CAT4OMController("127.0.0.1", 17300)


if __name__ == "__main__":
    unittest.main()
