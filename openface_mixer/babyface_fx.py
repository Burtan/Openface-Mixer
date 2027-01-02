"""Live ALSA controls for the proprietary Babyface Pro driver."""
import math

from . import fx, hardware

PAIRS = ("AN1/2", "PH3/4", "AS1/2", "ADAT3/4", "ADAT5/6", "ADAT7/8")
AMIXER = ["amixer", "-c", "BabyfacePro", "--"]


def controls(kind, channel):
    """Return EQ prefix, side within the ALSA control and shared bus level name."""
    pair, side = divmod(channel, 2)
    if kind == "out":
        return PAIRS[pair] + " Output EQ ", side, PAIRS[pair] + " FX Return"
    if kind == "play":
        return None, 0, f"PB{pair + 1} FX Send"
    if channel < 4:
        return f"AN{channel + 1} EQ ", 0, f"AN{channel + 1} FX Send"
    return PAIRS[pair] + " EQ ", side, PAIRS[pair] + " FX Send"


def write_control(name, side, value):
    # Read the other side at edit time. Another mixer may have changed it.
    ident = "name=" + name
    # The driver indexes the analog polarity switches even though names differ.
    if name in ("AN2 Phase Switch", "AN3 Phase Switch", "AN4 Phase Switch"):
        ident += f",index={int(name[2]) - 1}"
    out, error = hardware.run(AMIXER + ["cget", ident])
    if error:
        return error
    ctrl = hardware.parse_amixer_contents(out).get(name)
    if not ctrl or not ctrl["rw"] or side >= len(ctrl["values"]):
        return "Control unavailable"
    values = ctrl["values"]
    if values[side] == value:
        return None
    values[side] = value
    return hardware.run(AMIXER + ["cset", ident, ",".join(map(str, values))])[1]


MODEL = fx.MODELS["babyfacepro"]
PARAMS = {"eq": ("Enable", 1), "lc_freq": ("Low Cut Freq", 1),
          "lc_slope": ("Low Cut Slope", 1)}
for band in range(1, 4):
    for letter, param, scale in (("t", "Type", 1), ("f", "Freq", 1), ("g", "Gain", 10), ("q", "Q", 100)):
        PARAMS[f"eq_{letter}{band}"] = (f"Band {band} {param}", scale)

SWITCHES = (("Host FX", "Host FX Switch"), ("Post-FX meters", "Meter Post FX Switch"),
            ("AN 1/2 stereo FX send", "AN1/2 FX Send Stereo Switch"),
            ("AN 3/4 stereo FX send", "AN3/4 FX Send Stereo Switch"))


class Effects:
    """Keep live controls separate from the saved mix. Only explicit edits write ALSA."""
    model = MODEL

    def __init__(self):
        self.refresh()

    def refresh(self):
        out, self.error = hardware.run(AMIXER + ["contents"])
        self.ctrls = hardware.parse_amixer_contents(out or "")

    def value(self, name, side=0):
        ctrl = self.ctrls.get(name)
        if ctrl and ctrl["rw"] and side < len(ctrl["values"]):
            return ctrl["values"][side]
        return None

    def write(self, name, value, side=0):
        if self.value(name, side) is None:
            return "Control unavailable"
        error = write_control(name, side, value)
        if error:
            self.refresh()
        else:
            self.ctrls[name]["values"][side] = value
        return error

    def channel(self, kind, c):
        prefix, side, _ = controls(kind, c)
        ch = {}
        for key, (suffix, scale) in PARAMS.items():
            raw = self.value(prefix + suffix, side)
            if raw is None:
                return None
            ch[key] = raw / scale if scale != 1 else raw
        for b in range(1, 4):
            if not ch[f"eq_f{b}"]:
                ch[f"eq_t{b}"] = 0
                ch[f"eq_f{b}"] = MODEL.overrides["eq", f"f{b}"][3]
        ch["eq"] = bool(ch["eq"])
        ch["lc"] = bool(ch["lc_freq"])
        ch["lc_freq"] = ch["lc_freq"] or 100
        return ch

    def edit(self, kind, c, key, value, ch):
        prefix, side, _ = controls(kind, c)
        if key == "lc":
            key, value = "lc_freq", ch["lc_freq"] if value else 0
        # The driver reports 0 Hz for unused bands. Supply a useful frequency
        # when the user turns one on, without touching it on panel open.
        if (key.startswith("eq_t") and value and
                not self.value(prefix + PARAMS["eq_f" + key[-1]][0], side)):
            freq = "eq_f" + key[-1]
            error = self.edit(kind, c, freq, ch[freq], ch)
            if error:
                return error
        suffix, scale = PARAMS[key]
        return self.write(prefix + suffix, round(value * scale), side)

    def level(self, kind, c):
        raw = self.value(controls(kind, c)[2])
        if raw is None:
            return None
        unity = 16384 if kind == "out" else 4096
        return 20 * math.log10(raw / unity) if raw else float("-inf")

    def strip_active(self, kind, channels):
        for c in channels:
            pair, phase, side = strip_controls(kind, c)
            if self.value(phase, side) or self.value(controls(kind, c)[2]):
                return True
            if pair and (self.value(pair + " MS Processor Switch") or
                         self.value(pair + " Width") not in (100, None)):
                return True
        return False

    def set_level(self, kind, channels, db):
        unity = 16384 if kind == "out" else 4096
        raw = 0 if db is None else max(1, round(unity * 10 ** (db / 20)))
        for name in dict.fromkeys(controls(kind, c)[2] for c in channels):
            error = self.write(name, raw)
            if error:
                return error
        return None

    def apply(self, edits):
        """Check the entire change first. Restore earlier writes if the driver refuses one."""
        self.refresh()
        previous = []
        for name, side, value in edits:
            old = self.value(name, side)
            if old is None:
                return f"{name} unavailable"
            if old != value:
                previous.append((name, side, old, value))
        for i, (name, side, old, value) in enumerate(previous):
            error = self.write(name, value, side)
            if error:
                for n, s, original, _ in reversed(previous[:i]):
                    if write_control(n, s, original):
                        error += " · could not restore " + n
                self.refresh()
                return error
        return None

    def apply_eq(self, kind, channels, settings):
        edits = []
        for channel, data in zip(channels, settings, strict=True):
            ch, _ = fx.prepare_channel_preset("eq", data, MODEL, MODEL)
            prefix, side, _ = controls(kind, channel)
            if not ch["lc"]:
                ch["lc_freq"] = 0
            params = [(prefix + suffix, side, round(ch[key] * scale))
                      for key, (suffix, scale) in PARAMS.items() if key != "eq"]
            enable = (prefix + "Enable", side, int(ch["eq"]))
            edits.extend(params + [enable] if ch["eq"] else [enable] + params)
        return self.apply(edits)

    def bus_preset(self):
        self.refresh()
        values = {name: self.value(name) for name in BUS_LIMITS}
        return {k: v for k, v in values.items() if v is not None}

    def recall_bus(self, values):
        if (not isinstance(values, dict) or not values or
                any(k not in BUS_LIMITS or type(v) is not int or not 0 <= v <= BUS_LIMITS[k]
                    for k, v in values.items())):
            return "Invalid Babyface Pro FX preset"
        return self.apply([(name, 0, values[name]) for name in BUS_LIMITS if name in values])


# Host FX can bring unrelated playback into a live mix. Keep its switch manual.
BUS_LIMITS = {controls(kind, c)[2]: 4096 for kind in ("in", "play") for c in range(12)}
BUS_LIMITS.update({pair + " FX Return": 16384 for pair in PAIRS})
BUS_LIMITS.update({name: 1 for _, name in SWITCHES if name != "Host FX Switch"})


def strip_controls(kind, c):
    """ALSA pair name for width and M/S, and individual polarity control and side."""
    pair, side = divmod(c, 2)
    if kind == "out":
        return None, PAIRS[pair] + " Output Phase Switch", side
    if kind == "in" and c < 4:
        return ("AN1/2", "AN3/4")[pair], f"AN{c + 1} Phase Switch", 0
    name = f"PB{pair + 1}" if kind == "play" else PAIRS[pair]
    return name, name + " Phase Switch", side
