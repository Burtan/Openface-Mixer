"""Page 2 strip effects, page 3 effects units and page 4 Room EQ.

Use the device's existing parameter ranges and precision in both directions.
"""
import math

from . import fx, osc_remote as osc

# Names in the OSC table, in the order of the controls in fx.py.
SECTIONS = (
    (fx.LOWCUT, "lowcutEnable", "lowcutFreq lowcutGrade"),
    (fx.EQ, "eqEnable", "eqType1 eqGain1 eqFreq1 eqQ1 eqGain2 eqFreq2 eqQ2 "
                        "eqType3 eqGain3 eqFreq3 eqQ3"),
    (fx.DYNAMICS, "compexpEnable", "compexpGain compexpAttack compexpRelease "
                                   "compTrsh compRatio expTrsh expRatio"),
    (fx.AUTOLEVEL, "alevEnable", "alevMaxgain alevHeadroom alevRisetime"),
)
UNITS = (
    (fx.REVERB, "reverbEnable", "reverbType reverbPredelay reverbLowcut reverbRoomscale "
                               "reverbAttack reverbHold reverbRelease reverbHighcut reverbTime "
                               "reverbHighdamp reverbSmooth reverbVolume reverbWidth"),
    (fx.ECHO, "echoEnable", "echoType echoDelaytime echoFeedback echoHighcut echoVolume echoWidth"),
)
ROOM = {"t": "Type", "f": "Freq", "q": "Q", "g": "Gain"}
FREQUENCIES = {"lowcutFreq", "reverbLowcut", "reverbHighcut", "reverbHighdamp"}


def _bindings(view, st, dev, c):
    """Yield OSC name, destination dictionaries, key, and numeric range (None for a switch)."""
    hw = st.get("hw", {})
    data = hw.get("fx")
    m = dev.fx
    if view.page == 3:
        units = data or hw.get("fx_unit")
        if units:
            for section, switch, names in UNITS:
                parts = [units[section[0]]]
                yield switch, parts, "on", None
                for name, (key, *spec) in zip(names.split(), (m or fx.MODELS["ucx2"]).params(section),
                                              strict=True):
                    yield name, parts, key, spec
    elif m and data and c is not None:
        if view.page == 2 and view.kind != "play":
            parts = [data[view.kind][c]]
            if view.kind == "out":
                parts.append(data["out"][c + 1])
            for section, switch, names in SECTIONS:
                yield switch, parts, section[0], None
                for name, (key, *spec) in zip(names.split(), m.params(section), strict=True):
                    yield name, parts, section[0] + "_" + key, spec
        elif view.page == 4 and m.room_eq:
            parts = [data["room"][c + side] for side, on in enumerate((view.left, view.right)) if on]
            yield "reqEnable", parts, "on", None
            yield "reqDelay", parts, "delay", fx.ROOM_DELAY[1:]
            yield "reqVolumeCorr", parts, "volcal", fx.VOLUME_CAL[1:]
            for b in range(1, fx.ROOM_BANDS + 1):
                for key in fx.room_band_keys(b):
                    yield f"req{ROOM[key[0]]}{b}", parts, key, fx.room_param(m, key)


def _frequency(name):
    return name in FREQUENCIES or name.startswith(("reqFreq", "eqFreq"))


def _level(view, st, c):
    hw = st.get("hw", {})
    data = hw.get("fx")
    if view.page != 2 or c is None:
        return None
    if view.kind == "out":
        values = data["ret"] if data else hw.get("output_fx_return")
        if values:
            return "reverbReturn", values, [c, c + 1]
    elif data:
        return "reverbSend", data["send"][view.kind], [c]
    elif view.kind == "in" and hw.get("input_fx_send"):
        channels = [c, c + 1] if st["stereo"]["in"][c // 2] else [c]
        return "reverbSend", hw["input_fx_send"], channels


def apply(view, st, dev, c, name, value):
    v = min(1.0, max(0.0, value))
    level = _level(view, st, c)
    if level and name == level[0]:
        _, values, channels = level
        for ch in channels:
            values[ch] = round((1 - v) * fx.FX_MIN_DB, 1) if v or not dev.fx else None
        return osc.Result("fx")
    for address, parts, key, spec in _bindings(view, st, dev, c):
        if address != name:
            continue
        if spec is None:
            if v < 0.5:
                return osc.IGNORED
            new = not parts[0][key]
        else:
            scale, lo, hi, _ = spec
            x = 20 * 1000 ** v if _frequency(name) else lo + (hi - lo) * v
            raw = round(max(lo, min(hi, x)) * scale)
            new = raw if scale == 1 else raw / scale
        for part in parts:
            part[key] = new
        if view.page == 3 and not dev.fx:
            st["hw"]["fx_unit"]["controlled"]["reverb" if name.startswith("reverb") else "echo"] = True
        return osc.Result("fx")
    return osc.IGNORED


def snapshot(view, st, dev, c):
    s = {}
    if view.page == 2:
        # A bus change reuses the same TouchOSC controls. Clear unavailable
        # sends, returns and channel effects left over from the previous strip.
        s.update(reverbSend=0.0, reverbSendVal="", reverbReturn=0.0, reverbReturnVal="")
        if view.kind == "play" and dev.fx:
            for _, switch, names in SECTIONS:
                s[switch] = 0.0
                for param in names.split():
                    s[param], s[param + "Val"] = 0.0, ""
    level = _level(view, st, c)
    if level:
        name, values, _ = level
        db = values[c]
        s[name] = 0 if db is None else 1 - db / fx.FX_MIN_DB
        s[name + "Val"] = "-oo" if db is None or db <= fx.FX_MIN_DB else f"{db:.1f}"
    for name, parts, key, spec in _bindings(view, st, dev, c):
        v = parts[0][key]
        if spec is None:
            s[name] = float(v)
            continue
        _, lo, hi, _ = spec
        s[name] = math.log(v / 20, 1000) if _frequency(name) else (v - lo) / (hi - lo)
        label = f"{v:g}"
        if name in ("reverbType", "echoType", "lowcutGrade", "echoHighcut"):
            label = {"reverbType": fx.REVERB_TYPES, "echoType": fx.ECHO_TYPES,
                     "lowcutGrade": fx.SLOPES, "echoHighcut": fx.ECHO_HIGHCUTS}[name][int(v)]
        elif name.startswith(("eqType", "reqType")):
            label = dev.fx.eq_types[0 if name.endswith("1") else 1][int(v)]
        s[name + "Val"] = label
    return s


def _gain(st, dev, c):
    """Values, index, full scale in stored units, and units per dB."""
    hw = st.get("hw", {})
    if dev.key == "ff400" and hw:
        if c in dev.proto.MIC_INPUTS:
            return hw["mic_gain"], dev.proto.MIC_INPUTS.index(c), dev.proto.MIC_GAIN_MAX, 1
        if c in dev.proto.INST_INPUTS:
            return hw["line_gain"], dev.proto.INST_INPUTS.index(c), dev.proto.LINE_GAIN_MAX, 2
    if dev.family != "latter" or "in" not in hw:
        return None
    values = hw["in"].get("gain", [])
    proto = dev.proto
    mic = getattr(proto, "MIC_INPUTS", ())
    if dev.key in ("ufx", "ufxfw"):
        if c in mic:
            return values, mic.index(c), proto.MIC_GAIN_MAX_DB, 1
    elif c < len(values):
        return values, c, proto.MIC_GAIN_MAX_DB if c in mic else proto.LINE_GAIN_MAX_DB, 1


def channel_state(st, dev, kind, c, slot):
    """The bank has gain knobs. Page 2 also has separate left and right controls."""
    from .devices import UFX_INPUT_DEVICES
    s = {}
    stereo = c is not None and (kind == "out" or st["stereo"][kind][c // 2])
    if not slot and c is not None:
        phase = st.get("hw", {}).get(kind, {}).get("phase", [])
        s["phase"] = c < len(phase) and phase[c]
        s["phaseRight"] = stereo and c + 1 < len(phase) and phase[c + 1]
        s.update(width=0.5, widthVal="")
        if kind != "out" and dev.key in UFX_INPUT_DEVICES and stereo:
            width = st["input_width" if kind == "in" else "play_width"][c // 2]
            s.update(width=(width + 1) / 2, widthVal=f"{width:.2f}")
    for side, name in enumerate(["micgain" + slot] if slot else ["gain", "gainRight"]):
        gain = None
        if kind == "in" and c is not None and (not side or stereo):
            gain = _gain(st, dev, c if dev.key == "ucx2" else c + side)
        if gain:
            values, i, maximum, scale = gain
            s[name], s[name + "Val"] = values[i] / maximum, f"{values[i] / scale:g}"
        else:
            s[name], s[name + "Val"] = 0.0, ""
    return s


def channel_change(st, dev, kind, c, name, value):
    from .devices import UFX_INPUT_DEVICES
    stereo = kind == "out" or st["stereo"][kind][c // 2]
    v = min(1.0, max(0.0, value))
    if name == "width" and kind != "out" and stereo and dev.key in UFX_INPUT_DEVICES:
        st["input_width" if kind == "in" else "play_width"][c // 2] = round(2 * v - 1, 3)
    elif name in ("phase", "phaseRight") and v >= 0.5:
        phase = st.get("hw", {}).get(kind, {}).get("phase", [])
        if name == "phaseRight" and not stereo:
            return osc.IGNORED
        i = c + (name == "phaseRight")
        if i >= len(phase):
            return osc.IGNORED
        phase[i] = not phase[i]
    elif kind == "in" and name in ("gain", "gainRight", "micgain"):
        if name == "gainRight" and not stereo:
            return osc.IGNORED
        # The UCX II shares gain between linked inputs in hardware.
        linked = stereo and (name == "micgain" or dev.key == "ucx2")
        channels = [c, c + 1] if linked else [c + (name == "gainRight")]
        for ch in channels:
            gain = _gain(st, dev, ch)
            if not gain:
                return osc.IGNORED
            values, i, maximum, _ = gain
            new = round(v * maximum) if dev.key == "ff400" else round(v * maximum, 1)
            if dev.key == "ufxplus" and ch in dev.proto.MIC_INPUTS:
                hiz = st["hw"]["in"]["hiz"][dev.proto.MIC_INPUTS.index(ch)]
                new = dev.proto.mic_gain(new, hiz)
            values[i] = new
        if dev.family == "former":
            st["hw"]["edited"] = True
    else:
        return osc.IGNORED
    return osc.Result("hardware")
