"""Banked TotalMix FX control and feedback, including simultaneous UDP clients."""
import os
import socket
import threading
import time
import unittest
from unittest.mock import patch

from openface_mixer import config, model, osc_paged, osc_remote as osc
from openface_mixer.devices import DEVICES
from tests.test_controls import WindowCase

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PySide6.QtWidgets import QApplication
except ImportError:
    QApplication = None


class PageTest(unittest.TestCase):
    def setUp(self):
        self.dev = DEVICES["digiface"]
        self.st = config.ready_state(model.default_state(2), self.dev)
        self.v = osc_paged.View()
        self.mode = 1

    def send(self, path, value=1):
        return self.v.apply(self.st, self.dev, self.mode, None, path, [value])

    def snapshot(self):
        return self.v.snapshot(self.st, self.dev, self.mode, None)

    def test_submix_is_a_physical_output_and_navigation_is_local(self):
        self.send("/setSubmix", 3)
        self.send("/1/volume1", osc.db_to_faderlin(-16))
        self.send("/1/pan1", 0.25)
        self.assertEqual(self.st["selected"], 2)
        self.assertEqual(self.st["sends"]["in"][0][1], [-16, -0.5])
        self.assertIsNone(self.st["sends"]["in"][0][0][0])
        s = self.snapshot()
        self.assertEqual(s["/1/volume1Val"], "-16.0")
        self.assertEqual(s["/1/pan1"], 0.25)
        self.assertEqual(s["/1/labelSubmix"], "AD1 3/4")
        self.send("/1/busOutput")
        self.send("/1/solo/1/3")
        self.send("/1/volume1", 0)
        self.assertIsNone(self.st["out"][0]["gain"])
        self.assertEqual(self.v.pair, 2)
        self.assertEqual(self.snapshot()["/1/solo/1/3"], 1)
        self.assertEqual(self.send("/1/cue/1/3").value, (2, True))

    def test_stereo_strips_count_once(self):
        self.send("/1/busPlayback")
        self.send("/1/bank+")
        self.send("/1/bank+", 0)
        self.assertEqual(self.v.start, 8)
        self.send("/1/track-")
        self.send("/1/mute/1/1", 1)
        self.assertEqual(self.st["mute"]["play"][13:17], [False, True, True, False])
        self.send("/1/mute/1/1", 0)
        self.assertFalse(any(self.st["mute"]["play"]))
        self.send("/setOffsetInBank", 3)
        self.send("/2/mute", 1)
        self.send("/2/mute", 0)
        self.assertTrue(self.st["mute"]["play"][20])
        self.assertEqual(self.snapshot()["/2/trackname"], "AD3 5/6")
        self.send("/2/track+")
        self.assertEqual(self.send("/2/stereo").value, ("play", 22, False))
        self.send("/setBankStart", 30)
        self.assertEqual(self.snapshot()["/2/trackname"], "AD4 7/8")
        self.send("/2/volume", 0.5)
        for c in (30, 31):
            self.assertAlmostEqual(self.st["sends"]["play"][c][0][0], osc.faderlin_to_db(0.5), 2)
        self.send("/setBankStart", 29)
        self.assertEqual(self.snapshot()["/2/trackname"], "AD4 7/8")

    def test_mirrors_and_trim(self):
        self.st["mirror"]["out:2"] = 1
        self.send("/setSubmix", 4)
        self.st["trim"] = True
        self.st["sends"]["in"][0][1][0] = -12
        self.st["sends"]["in"][0][3][0] = -30
        self.send("/1/volume1", osc.db_to_faderlin(-10))
        self.assertEqual(self.st["sends"]["in"][0][1][0], -10)
        self.assertEqual(self.st["sends"]["in"][0][3][0], -28)

    def test_selected_faders_and_saved_groups(self):
        self.send("/1/busOutput")
        for i in range(3):
            self.st["out"][i]["gain"] = -20
        self.st["groups"] = {"out:0": 1, "out:2": 1}
        self.send("/3/faderGroups/4/1")
        self.assertEqual(self.snapshot()["/3/faderGroups/4/1"], 1)
        self.send("/1/volume1", osc.db_to_faderlin(-16))
        self.send("/1/select/1/1")
        self.send("/1/select/1/2")
        self.send("/1/volume1", osc.db_to_faderlin(-18))
        self.assertEqual([o["gain"] for o in self.st["out"][:3]], [-18, -22, -16])
        self.st["custom_names"] = True
        self.st["names"]["out:1"] = "Phones"
        self.send("/setSubmix", 2)
        self.assertEqual(self.snapshot()["/1/labelSubmix"], "Phones")
        self.assertEqual(self.snapshot()["/1/trackname2"], "Phones")

    def test_migrate_global_only_settings(self):
        r = osc.remote_settings({"remote": {"enabled": True, "port": 7788, "bank_size": -4}})
        self.assertEqual((r["enabled"], r["paged"], r["port"], r["bank_size"]), (True, False, 7788, 8))

    def test_gain_phase_and_width(self):
        self.dev = DEVICES["ufxplus"]
        self.st = config.ready_state(model.default_state(), self.dev)
        self.send("/1/micgain1", 0.5)
        self.assertAlmostEqual(self.snapshot()["/1/micgain1"], 0.5)
        self.send("/2/phase")
        self.send("/2/phase", 0)
        self.assertTrue(self.snapshot()["/2/phase"])
        self.send("/2/busPlayback")
        self.send("/2/width", 0.75)
        self.assertEqual(self.st["play_width"][0], 0.5)

    def test_control_room_and_groups(self):
        self.st["control_room"]["main"] = 3
        self.send("/1/mastervolume", osc.db_to_faderlin(-24))
        self.assertEqual(self.st["out"][3]["gain"], -24)
        self.send("/1/mainDim")
        self.send("/1/mainDim", 0)
        self.assertTrue(self.st["control_room"]["dim"])
        self.assertEqual(self.send("/1/mainRecall").kind, "mainRecall")
        self.assertEqual(self.send("/3/snapshots/8/1").value, 0)
        self.assertEqual(self.send("/3/snapshots/1/1").value, 7)
        self.assertIs(self.send("/3/snapshots/1/1", 0), osc.IGNORED)
        self.st["active_slot"] = 0
        self.assertEqual(self.snapshot()["/3/snapshots/8/1"], 1)
        self.assertEqual(self.send("/3/soloGroups/4/1").value, ("solo", 1))
        self.assertEqual(self.send("/3/muteGroups/1/1").value, ("mute", 4))

    def test_levels_and_empty_slots(self):
        self.dev = DEVICES["babyfacepro"]
        self.send("/1/busOutput")
        peaks = {"/level/out/0": -30, "/level/out/1": -3}
        s = self.v.levels(self.st, self.dev, 1, peaks)
        self.assertGreater(s["/1/level1Right"], s["/1/level1Left"])
        self.assertEqual(s["/1/level1RightVal"], "-3.0")
        self.assertEqual(s["/1/level8Left"], 0)
        self.assertEqual(self.snapshot()["/1/trackname8"], "")
        self.send("/2")
        self.assertEqual(self.v.levels(self.st, self.dev, 1, peaks)["/2/levelLeftVal"], "-30.0")

    def test_unavailable_controls_and_bad_packets(self):
        for path, v in (("/1/volume0", 1), ("/1/volume9", 1), ("/1/mute/1/2", float("nan")),
                        ("/setSubmix", -1), ("/setOffsetInBank", 8), ("/setBankStart", 32),
                        ("/setBankStart", 0.5), ("/2/eqEnable", 1), ("/3/echoEnable", 1),
                        ("/3/snapshots/9/1", 1), ("/4/reqEnable", 1), ("/1/mainDim", "1")):
            self.assertIs(self.send(path, v), osc.IGNORED, path)
        self.assertEqual((self.v.start, self.v.offset, self.v.pair), (0, 0, 0))

    def test_effects_and_room_sides(self):
        self.dev = DEVICES["ucx2"]
        self.st = config.ready_state(model.default_state(), self.dev)
        data = self.st["hw"]["fx"]
        self.send("/2/eqEnable")
        self.send("/2/eqEnable", 0)
        self.send("/2/eqFreq1", 1/3)
        self.send("/2/eqGain2", 0.75)
        self.assertTrue(data["in"][0]["eq"])
        self.assertEqual(data["in"][0]["eq_f1"], 200)
        self.assertEqual(data["in"][0]["eq_g2"], 10)
        self.assertAlmostEqual(self.snapshot()["/2/eqFreq1"], 1/3)
        self.send("/3/reverbEnable")
        self.send("/3/echoDelaytime", 0.5)
        self.assertTrue(data["reverb"]["on"])
        self.assertEqual(data["echo"]["delay"], 1)
        self.send("/4/leftChannel")
        self.send("/4/reqGain9", 1)
        self.assertEqual(self.v.kind, "out")
        self.assertEqual(data["room"][1]["g9"], 20)
        self.assertEqual(data["room"][0]["g9"], 0)
        self.assertEqual(self.snapshot()["/4/reqGain9"], 1)

    def test_channel_page_clears_unavailable_controls(self):
        self.dev = DEVICES["ucx2"]
        self.st = config.ready_state(model.default_state(), self.dev)
        model.set_stereo(self.st, "in", 0, True)
        self.send("/2/gainRight", 0.6)
        self.assertAlmostEqual(self.snapshot()["/2/gain"], 0.6)
        self.assertEqual(self.st["hw"]["in"]["gain"][:2], [45, 45])
        self.send("/2/eqEnable")
        self.send("/2/busPlayback")
        self.assertEqual(self.snapshot()["/2/eqEnable"], 0)
        self.assertEqual(self.snapshot()["/2/eqFreq1Val"], "")
        self.send("/2/reverbSend", 0.5)
        self.assertEqual(self.snapshot()["/2/reverbSendVal"], "-32.5")
        self.send("/2/busOutput")
        self.assertEqual(self.snapshot()["/2/reverbSendVal"], "")
        self.send("/2/busInput")
        self.assertEqual(self.snapshot()["/2/eqEnable"], 1)

    def test_every_device_and_speed(self):
        for self.dev in DEVICES.values():
            self.st = config.ready_state(model.default_state(), self.dev)
            for self.mode in (1, 2, 4):
                for bus in osc_paged.BUSES:
                    self.send("/1/" + bus)
                    self.send("/1/bank+")
                    for page in range(1, 5):
                        self.send(f"/{page}")
                        snapshot = self.snapshot()
                        self.assertTrue(all(k.startswith(f"/{page}/") for k in snapshot))
                        osc.messages(snapshot)


@unittest.skipUnless(QApplication, "needs PySide6")
class DualProtocolTest(unittest.TestCase):
    def setUp(self):
        from PySide6.QtNetwork import QHostAddress
        from openface_mixer.remote_link import RemoteLink
        self.app = QApplication.instance() or QApplication([])
        self.dev = DEVICES["babyfacepro"]
        self.st = config.ready_state(model.default_state(), self.dev)
        self.link = RemoteLink(lambda: osc.snapshot(self.st, self.dev, 1, set(), True),
                               context=lambda: (self.st, self.dev, 1, None))
        self.link.received.connect(lambda a, args: osc.apply(self.st, self.dev, 1, a, args))
        self.link.set_modes(True, True, 8)
        self.assertTrue(self.link.start(0, QHostAddress.LocalHost), self.link.status)
        self.addCleanup(self.link.deleteLater)
        self.addCleanup(self.link.stop)
        self.link._publish_timer.stop()
        self.link._level_timer.stop()
        self.address = ("127.0.0.1", self.link.sock.port)
        self.first, self.second, self.absolute = (self.client() for _ in range(3))

    def client(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(sock.close)
        sock.bind(("127.0.0.1", 0))
        sock.setblocking(False)
        return sock

    def send(self, sock, *commands):
        messages = [osc.encode_message(a, *args) for a, *args in commands]
        done = threading.Event()
        self.link.batch_finished.connect(done.set)
        try:
            sock.sendto(osc.encode_bundles(messages)[0], self.address)
            self.wait(lambda: done.is_set() and self.link._pending is None)
        finally:
            self.link.batch_finished.disconnect(done.set)

    def wait(self, done):
        deadline = time.monotonic() + 2
        while not done() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.001)
        self.assertTrue(done())

    def read(self, sock):
        self.wait(lambda: not self.link.sock.outgoing.unfinished_tasks)
        out = {}
        while True:
            try:
                for a, args in osc.decode(sock.recv(65535)):
                    out[a] = args[0]
            except BlockingIOError:
                return out

    def test_independent_controllers_with_bidirectional_feedback(self):
        self.send(self.first, ("/1/busPlayback", 1), ("/setSubmix", 2))
        self.send(self.second, ("/1/busPlayback", 1), ("/setSubmix", 0))
        self.assertEqual(self.read(self.first)["/1/labelSubmix"], "PH 3/4")
        self.assertEqual(self.read(self.second)["/1/labelSubmix"], "AN 1/2")
        self.send(self.absolute, ("/sendstate",))
        self.link.publish()
        self.assertIn("/status/device", self.read(self.absolute))
        self.send(self.absolute, ("/mix/pb/0/2/fader", -10))
        self.link.publish()
        self.assertEqual(self.read(self.first)["/1/volume1Val"], "-10.0")
        self.assertNotIn("/1/volume1", self.read(self.second))
        self.send(self.first, ("/1/volume1", 0.6))
        self.link.publish()
        feedback = self.read(self.absolute)
        self.assertAlmostEqual(feedback["/mix/pb/0/2/faderlin"], 0.6, places=3)
        self.assertFalse(any(a.startswith("/1/") for a in feedback))
        self.assertEqual(self.st["sends"]["play"][0][0][0], 0)
        self.send(self.first, ("/2",))
        self.assertIn("/2/trackname", self.read(self.first))
        self.link.add_peaks("play", [0, 1], [1, 0.5])
        self.link._send_levels()
        self.assertIn("/2/levelLeft", self.read(self.first))
        self.assertIn("/1/level1Right", self.read(self.second))
        self.assertIn("/level/pb/0", self.read(self.absolute))

    def test_mixed_bundle_and_independent_switches(self):
        self.send(self.first, ("/1/busOutput", 1), ("/output/0/volume", -20), ("/1/mute/1/2", 1))
        self.assertEqual(self.read(self.first)["/1/volume1Val"], "-20.0")
        self.assertTrue(self.st["out"][1]["mute"])
        self.link.set_modes(False, True, 8)
        self.send(self.first, ("/output/0/volume", 1), ("/1/mute/1/2", 0))
        self.assertFalse(self.st["out"][1]["mute"])
        self.assertEqual(self.st["out"][0]["gain"], -20)
        self.link.set_modes(True, False, 8)
        self.send(self.first, ("/1/mastervolume", 1), ("/output/2/mute", 1))
        self.assertEqual(self.st["out"][0]["gain"], -20)
        self.assertTrue(self.st["out"][1]["mute"])
        self.assertFalse(self.link.pages)

    def test_same_host_separate_controllers_and_explicit_return_port(self):
        self.link.set_modes(False, True, 8)
        self.send(self.first, ("/1/busOutput", 1))
        self.link.set_target(*self.second.getsockname())
        self.link.publish()
        self.assertEqual(self.read(self.second)["/1/busOutput"], 1)
        self.send(self.second, ("/2/busPlayback", 1))
        self.assertIn("/2/volume", self.read(self.second))
        self.send(self.first, ("/1/busInput", 1))
        self.assertNotIn("/1/volume1", self.read(self.second))
        self.send(self.second, ("/2",))
        self.assertIn("/2/volume", self.read(self.second))

    def test_outgoing_port_and_expiry(self):
        self.link.set_modes(False, True, 8)
        self.link.set_target(*self.second.getsockname())
        self.link.publish()
        self.assertIn("/1/volume1", self.read(self.second))
        self.send(self.first, ("/2/busOutput", 1))
        self.assertIn("/2/volume", self.read(self.second))
        self.link.pages[self.first.getsockname()].seen -= 61
        self.link.publish()
        self.assertFalse(self.link.pages)
        self.send(self.first, ("/2/volume", 0.5))
        self.assertIn("/2/volume", self.read(self.second))
        self.assertAlmostEqual(self.st["out"][0]["gain"], osc.faderlin_to_db(0.5), 2)
        self.link.set_target("", 9001)
        self.link.pages[self.first.getsockname()].seen -= 61
        self.link.publish()
        self.assertFalse(self.link.wants_levels())

    def test_no_feedback_loop(self):
        self.link.set_target(*self.address)
        self.link.publish()
        self.wait(lambda: not self.link.sock.outgoing.unfinished_tasks)
        self.assertFalse(self.link.sock.incoming)
        self.assertFalse(self.link.clients)

    def test_worker_handles_codec_while_qt_owns_mixer(self):
        decoded, encoded, applied = [], [], []
        decode, messages = osc.decode, osc.messages

        def receive(*args):
            decoded.append(threading.current_thread())
            return decode(*args)

        def reply(values):
            encoded.append(threading.current_thread())
            return messages(values)

        self.link.received.connect(lambda *_: applied.append(threading.current_thread()))
        with patch.object(osc, "decode", receive), patch.object(osc, "messages", reply):
            self.send(self.first, ("/output/0/mute", 1), ("/sendstate",))
            self.wait(lambda: not self.link.sock.outgoing.unfinished_tasks)
        self.assertTrue(decoded and encoded)
        self.assertEqual(set(decoded + encoded), {self.link.sock.thread})
        self.assertEqual(applied, [threading.current_thread()] * 2)

    def test_a_big_bundle_yields_and_preserves_order(self):
        from openface_mixer.remote_link import MAX_MESSAGES
        received, batches = [], []
        self.link.received.connect(lambda a, args: received.append(args[0]))
        self.link.batch_finished.connect(lambda: batches.append(len(received)))
        messages = [osc.encode_message("/test", i) for i in range(500)]
        self.first.sendto(osc.encode_bundles(messages, 65507)[0], self.address)
        self.wait(lambda: len(received) == len(messages))
        self.assertEqual(received, list(range(500)))
        self.assertGreater(len(batches), 1)
        self.assertLessEqual(max(b - a for a, b in zip([0] + batches, batches)), MAX_MESSAGES)

    def test_malformed_packet_does_not_stop_the_worker(self):
        self.first.sendto(b"not OSC", self.address)
        self.send(self.first, ("/output/0/mute", 1))
        self.assertTrue(self.st["out"][0]["mute"])
        self.assertTrue(self.link.sock.thread.is_alive())

    def test_restart_discards_queued_commands_and_releases_port(self):
        from PySide6.QtNetwork import QHostAddress
        old = self.link.sock
        self.link._read_timer.stop()
        self.first.sendto(osc.encode_message("/output/0/mute", 1), self.address)
        self.wait(lambda: old.incoming)
        self.assertTrue(self.link.start(old.port, QHostAddress.LocalHost))
        self.assertFalse(old.thread.is_alive())
        self.send(self.first, ("/output/2/mute", 1))
        self.assertFalse(self.st["out"][0]["mute"])
        self.assertTrue(self.st["out"][1]["mute"])

    def test_idle_controller_resumes_the_same_mix(self):
        self.send(self.first, ("/1/busPlayback", 1), ("/setSubmix", 2))
        self.link.pages[self.first.getsockname()].seen -= 61
        self.link.publish()
        self.assertFalse(self.link.wants_levels())
        self.send(self.first, ("/1/volume1", 0.6))
        self.assertAlmostEqual(self.st["sends"]["play"][0][1][0], osc.faderlin_to_db(0.6), 2)
        self.assertIsNone(self.st["sends"]["in"][0][0][0])


class RemoteWindowTest(WindowCase):
    device = "ucx2"

    def test_fader_burst_shares_matrix_writes_and_allows_ui_events(self):
        from PySide6.QtCore import QTimer
        from PySide6.QtNetwork import QHostAddress
        link = self.w.remote
        link.set_modes(True, True, 8)
        self.assertTrue(link.start(0, QHostAddress.LocalHost))
        self.addCleanup(link.stop)
        messages = [osc.encode_message("/output/0/volume", -i / 10) for i in range(400)]
        ticks = []
        timer = QTimer(interval=2, timeout=lambda: ticks.append(self.w.st["out"][0]["gain"]))
        timer.start()
        self.addCleanup(timer.stop)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client, patch.object(
                self.w, "push_matrix", wraps=self.w.push_matrix) as push:
            client.sendto(osc.encode_bundles(messages, 65507)[0], ("127.0.0.1", link.sock.port))
            deadline = time.monotonic() + 3
            while self.w.st["out"][0]["gain"] != -39.9 and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.001)
            self.assertEqual(self.w.st["out"][0]["gain"], -39.9)
            self.assertTrue(any(gain is not None and -39.9 < gain < 0 for gain in ticks))
            self.assertGreater(push.call_count, 0)
            self.assertLess(push.call_count, len(messages) // 2)

    def test_switches_share_socket_and_refresh_open_panels(self):
        from PySide6.QtNetwork import QHostAddress
        panel, link = self.w.remote_panel, self.w.remote
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.bind(("127.0.0.1", 0))
            panel.port.setValue(probe.getsockname()[1])
        start = link.start
        with patch.object(link, "start", lambda port: start(port, QHostAddress.LocalHost)):
            panel.enabled.click()
            sock = link.sock
            self.assertIsNotNone(sock)
            self.addCleanup(link.stop)
            panel.paged.click()
            self.assertIs(link.sock, sock)
            self.assertTrue(self.w.st["remote"]["paged"])
            self.w.open_fx_panel(self.w.row_out.strips[0], "room")
            self.w.show_fx_unit(True)
            messages = [osc.encode_message(a, 1) for a in (
                "/output/0/mute", "/3/reverbEnable", "/4/reqEnable", "/4/reqGain1")]
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
                client.sendto(osc.encode_bundles(messages)[0], ("127.0.0.1", panel.port.value()))
                deadline = time.monotonic() + 2
                while self.w.fx_panels["room", "out:0"].knobs["g1"].value != 20 and time.monotonic() < deadline:
                    self.settle()
                    time.sleep(0.001)
            self.assertTrue(self.w.row_out.strips[0].mute.isChecked())
            self.assertTrue(self.w.fx_panels["unit", ""].rv_on.isChecked())
            room = self.w.fx_panels["room", "out:0"]
            self.assertTrue(room.on.isChecked())
            self.assertEqual(room.knobs["g1"].value, 20)
            panel.enabled.click()
            self.assertIs(link.sock, sock)
            panel.paged.click()
            self.assertIsNone(link.sock)
