import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openface_mixer import babyface_pro, config, control_room, hardware, model
from tests.test_controls import WindowCase
from openface_mixer.devices import DEVICES


class BabyfaceProTest(unittest.TestCase):
    def test_detection(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(hardware, "ASOUND_CARDS", Path(tmp) / "cards"):
            card = Path(tmp) / "card2"
            card.mkdir()
            (card / "usbid").write_text("0424:3fb7\n")
            self.assertFalse(DEVICES["babyfacepro"].present())
            (card / "usbid").write_text("2a39:3fb0\n")
            self.assertTrue(DEVICES["babyfacepro"].present())
            (card / "usbid").unlink()
            (Path(tmp) / "cards").write_text(" 2 [BabyfacePro    ]: BabyfacePro - Babyface Pro\n")
            self.assertTrue(DEVICES["babyfacepro"].present())

    def test_channels(self):
        dev = DEVICES["babyfacepro"]
        for mode in (1, 2, 4):
            self.assertEqual(dev.phones_pair(mode), 1)
            for kind in ("in", "play", "out"):
                self.assertEqual(dev.pcm_channels(kind, mode), list(range(4 + 8 // mode)))
                self.assertEqual(dev.pair_label(kind, 2, mode), "AN 3/4" if kind == "in" else "PH 3/4")
                self.assertEqual(dev.pair_label(kind, 4, mode), "ADAT 1/2")

    def test_pro_defaults(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(config, "CONFIG_DIR", Path(tmp)):
            self.assertEqual(DEVICES["babyfacepro"].meter_rms, ("in", "play", "out"))
            state, _ = config.load_state(DEVICES["babyfacepro"])
            self.assertEqual([o["gain"] for o in state["out"][:3]], [None, None, None])
            self.assertEqual(state["stereo"]["in"][:6], [False, False] + [True] * 4)

    def test_output_wheel(self):
        st = model.default_state(1)
        cr = control_room.control_room(st)
        turn = babyface_pro.follow_panel
        self.assertTrue(turn(st, [(0, 0, 143), (1, 0, 177), (2, 0, 1)]))
        self.assertEqual([o["gain"] for o in st["out"][:3]], [-19, -2, -90])
        st["out"][1]["mute"] = True
        self.assertFalse(turn(st, [(1, 0, 181)]))
        self.assertEqual(st["out"][1], {"gain": -2, "mute": True})
        cr.update(main_b=2, speaker_b=True, dim=True, dim_db=-20)
        self.assertTrue(turn(st, [(2, 0, 101), (0, 0, 193)]))
        self.assertEqual(st["out"][0]["gain"], -20)
        self.assertEqual(st["out"][2]["gain"], -90)
        self.assertTrue(turn(st, [(2, 0, 0)]))
        self.assertIsNone(st["out"][0]["gain"])

    def test_mix_wheel(self):
        st = config.fresh_state(model.default_state(1), DEVICES["babyfacepro"])
        st["selected"] = 0
        self.assertTrue(babyface_pro.follow_panel(st, [(1, 1, 5793), (2, 5, 4096)]))
        self.assertEqual(st["selected"], 0)
        self.assertEqual(st["sends"]["in"][0][1], [0, 0])
        self.assertIsNone(st["sends"]["in"][0][0][0])
        for c in (4, 5):
            self.assertEqual(st["sends"]["in"][c][2], [-6.02, 0])
        self.assertTrue(babyface_pro.follow_panel(st, [(1, 1, 0)]))
        self.assertIsNone(st["sends"]["in"][0][1][0])


class BabyfaceWindowTest(WindowCase):
    device = "babyfacepro"

    def test_panel_updates_mixer_and_control_room(self):
        w = self.w
        changes = {0: 0x1008d, 6: 0x200b1, 1: 0x30000 + 5793}
        with patch.object(w.engine, "panel_changes", return_value=changes), \
                patch.object(w.engine, "write_matrix") as write:
            w.follow_panel()
            self.assertEqual(write.call_args.kwargs["panel"], changes)
        self.assertAlmostEqual(w.strips["out:0"].fader.db(), -20)
        self.assertAlmostEqual(w.strips["out:1"].fader.db(), -2)
        self.assertEqual(w.st["selected"], 1)
        self.assertEqual(w.strips["in:0"].fader.db(), float("-inf"))
        w.select_out(0, by_pair=True)
        self.assertAlmostEqual(w.strips["in:0"].fader.db(), 0)
        phones = next(s for s in w.control_strips if s.output_pair == 1)
        self.assertAlmostEqual(phones.fader.db(), -2)
        self.assertTrue(w._save_timer.isActive())

    @staticmethod
    def controls():
        from openface_mixer.babyface_fx import PARAMS
        data = {"PB2 FX Send": "2048", "AN1/2 FX Return": "0", "Host FX Switch": "off"}
        for key, (suffix, scale) in PARAMS.items():
            raw = {"eq": "on,off", "eq_t2": "1,0", "eq_g2": "20,5", "eq_f2": "500,0"}.get(
                key, "100,100" if scale == 100 else "0,0")
            data["AN1/2 Output EQ " + suffix] = raw
        return "".join(f"numid={i},iface=MIXER,name='{name}'\n"
                       f"  ; type=INTEGER,access=rw------,values=2\n  : values={value}\n"
                       for i, (name, value) in enumerate(data.items(), 1))

    def test_shared_eq_edits_one_side_and_preserves_external_changes(self):
        from openface_mixer.fx_panels import EqPanel
        from openface_mixer import fx
        w = self.w
        with patch.object(hardware, "run", return_value=(self.controls(), None)) as run:
            w.refresh_live_fx()
            w.strips["out:0"].eq_btn.click()
            panel = w.fx_panels["eq", "out:0"]
            self.assertIsInstance(panel, EqPanel)
            self.assertFalse(w.strips["out:0"].dyn_btn.isVisible())
            self.assertEqual(len(fx.eq_filters(panel.ch, panel.m)), 1)
            self.assertEqual(panel.knobs["eq_g2"].value, 2.0)
            panel.channel.setCurrentIndex(1)
            self.assertEqual(panel.knobs["eq_g2"].value, 0.5)
            panel.channel.setCurrentIndex(0)
            self.assertTrue(all(call.args[0][-1] == "contents" for call in run.call_args_list))
            run.return_value = (self.controls().replace("20,5", "20,57"), None)
            panel.knobs["eq_g2"].set_value(-3.2, emit=True)
            self.assertEqual(run.call_args.args[0][-3:],
                             ["cset", "name=AN1/2 Output EQ Band 2 Gain", "-32,57"])
            self.assertEqual(panel.knobs["eq_g2"].value, -3.2)
            panel.close()

    def test_strip_fx_and_unavailable_driver(self):
        w = self.w
        with patch.object(hardware, "run", return_value=(self.controls(), None)):
            w.fill_live_fx_menu()
            strip = w.strips["play:2"]
            self.assertTrue(strip.fx_enable.isChecked())
            self.assertAlmostEqual(strip.fx_fader.db(), -6.02, places=1)
            with patch("openface_mixer.babyface_fx.write_control", return_value=None) as write:
                strip.fx_fader.changed.emit(0)
                write.assert_called_once_with("PB2 FX Send", 0, 4096)
                w.fx_btn.menu().actions()[0].trigger()
                write.assert_called_with("Host FX Switch", 0, 1)
                w.set_strip_fx(w.strips["out:0"], 0)
                write.assert_called_with("AN1/2 FX Return", 0, 16384)
                self.assertTrue(w.control_strips[0].fx_enable.isChecked())
            with patch("openface_mixer.babyface_fx.write_control", return_value="offline"):
                strip.fx_enable.click()
                self.assertTrue(strip.fx_enable.isChecked())
        with patch.object(hardware, "run", return_value=(None, "missing")):
            w.refresh_live_fx()
            self.assertFalse(strip.fx_enable.isEnabled())
            self.assertFalse(w.strips["out:0"].eq_btn.isEnabled())

    def test_selected_channel_preset_and_reset(self):
        from openface_mixer import app
        w = self.w
        with patch.object(hardware, "run", return_value=(self.controls(), None)), \
                patch("openface_mixer.babyface_fx.write_control", return_value=None) as write:
            w.open_fx_panel(w.strips["out:0"], "eq")
            key = ("eq", "out:0")
            panel = w.fx_panels[key]
            self.assertFalse(panel.presets_btn.isHidden())
            with patch.object(app.QInputDialog, "getText", return_value=("Pro test", True)):
                w.store_channel_fx_preset(key)
            self.assertEqual(w.channel_fx_banks()["eq"]["Pro test"]["data"]["eq_t2"], 1)
            panel.channel.setCurrentIndex(1)
            w.recall_channel_fx_preset(key, "Pro test")
            self.assertTrue(all(call.args[1] == 1 for call in write.call_args_list))
            write.assert_called_with("AN1/2 Output EQ Enable", 1, 1)
            panel.channel.setCurrentIndex(0)
            write.reset_mock()
            panel.reset_btn.click()
            self.assertEqual(write.call_args_list[0].args, ("AN1/2 Output EQ Enable", 0, 0))
            self.assertFalse(panel.ch["eq"])
            panel.close()

    def test_driver_settings_and_bus_presets(self):
        from openface_mixer import app
        from openface_mixer.channel_settings import ChannelSettings
        from openface_mixer.fx_panels import ValueKnob
        from PySide6.QtWidgets import QCheckBox
        w = self.w
        data = self.controls() + (
            "numid=125,iface=MIXER,name='PB2 Width'\n  ; type=INTEGER,access=rw------\n  : values=100\n"
            "numid=156,iface=MIXER,name='PB2 Phase Switch'\n  ; type=BOOLEAN,access=rw------\n"
            "  : values=off,off\n")
        with patch.object(hardware, "run", return_value=(data, None)), \
                patch("openface_mixer.babyface_fx.write_control", return_value=None) as write:
            w.strips["play:2"].settings_btn.click()
            popup = w.findChild(ChannelSettings)
            self.assertIsNotNone(popup)
            width = next(k for k in popup.findChildren(ValueKnob) if k.label == "Width")
            width.set_value(-0.25, emit=True)
            write.assert_called_with("PB2 Width", 0, -25)
            popup.findChildren(QCheckBox)[1].click()
            write.assert_called_with("PB2 Phase Switch", 1, 1)
            popup.close()
            w.fill_live_fx_menu()
            w.fill_fx_presets()
            self.assertEqual(len(w.fx_preset_menu.actions()), 10)
            with patch.object(app.QInputDialog, "getText", return_value=("FX test", True)), \
                    patch.object(w, "save"):
                w.store_fx_preset(0)
            bus = w.st["fx_presets"][0]["data"]["babyfacepro"]
            self.assertNotIn("Host FX Switch", bus)
            self.assertNotIn("PB2 Width", bus)
            bus["PB2 FX Send"] = 1024
            w.recall_fx_preset(0)
            write.assert_called_with("PB2 FX Send", 0, 1024)

    def test_failed_bus_recall_rolls_back_and_rejects_unrelated_writes(self):
        driver = self.w.live_fx
        with patch.object(hardware, "run", return_value=(self.controls(), None)), \
                patch("openface_mixer.babyface_fx.write_control", side_effect=[None, "failed", None]) as write:
            for bad in ({"Host FX Switch": 1}, {"PB2 FX Send": 4097}, {"PB2 FX Send": True}):
                self.assertTrue(driver.recall_bus(bad))
            write.assert_not_called()
            self.assertEqual(driver.recall_bus({"PB2 FX Send": 42, "AN1/2 FX Return": 8}), "failed")
            write.assert_called_with("PB2 FX Send", 0, 2048)

    def test_strip_copy_paste_keeps_sides_and_duplicates_mono(self):
        w = self.w
        strip = w.strips["out:0"]
        with patch.object(hardware, "run", return_value=(self.controls(), None)), \
                patch.object(w.live_fx, "apply_eq", return_value=None) as apply:
            w.copy_effects(strip)
            w.paste_effects(strip)
            self.assertEqual([ch["eq_g2"] for ch in apply.call_args.args[2]], [2, 0.5])
            w.fx_clipboard = w.fx_clipboard[:1]
            w.paste_effects(strip)
            self.assertEqual([ch["eq_g2"] for ch in apply.call_args.args[2]], [2, 2])


class BabyfacePresetTest(unittest.TestCase):
    def test_cross_device_eq_and_low_cut(self):
        from openface_mixer import fx
        pro, fireface = fx.MODELS["babyfacepro"], fx.MODELS["ff802"]
        data = fx.copy_channel_preset(fx.default_channel(fireface), "eq")
        data["lc"] = True
        converted, _ = fx.prepare_channel_preset("eq", data, fireface, pro)
        self.assertTrue(converted["lc"] and converted["eq"])
        self.assertEqual([converted[f"eq_t{b}"] for b in range(1, 4)], [0, 0, 0])
        converted.update(eq_g1=12.0, eq_t2=2, eq_q2=8.5, eq_g2=-22.0)
        result, changes = fx.prepare_channel_preset("eq", converted, pro, fireface)
        self.assertTrue(changes)
        self.assertEqual(result["eq_g1"], 0)
        self.assertEqual(result["eq_q2"], 5)
        self.assertEqual(result["eq_g2"], -20)
        self.assertNotIn("eq_t2", result)
        converted["eq_t2"] = 4
        with self.assertRaises(ValueError):
            fx.prepare_channel_preset("eq", converted, pro, fireface)
