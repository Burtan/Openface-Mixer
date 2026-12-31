"""TotalMix FX's bank-based OSC, per controller. No Qt or network I/O.

RME's OSC tables (1.96): https://www.rme-audio.de/downloads/osc_table_totalmix_new.zip
Physical channel numbers are zero based. A stereo strip uses one bank slot.
"""
import re
from dataclasses import dataclass, field

from . import control_room, model, osc_effects, osc_remote as osc
from .osc_remote import IGNORED, Result

BUSES = {"busInput": "in", "busPlayback": "play", "busOutput": "out"}
SWITCHES = {"mainDim": "dim", "mainMono": "mainmono", "mainExtIn": "externalin",
            "mainTalkback": "talkback", "mainSpeakerB": "speakerb"}
DIRECT = ("/setSubmix", "/setBankStart", "/setOffsetInBank")
PAGE = re.compile(r"/([1-4])(?:/(.*))?")
STRIP = re.compile(r"(volume|pan|micgain|mute/1/|solo/1/|cue/1/|select/1/)([1-9][0-9]?)")
GROUP = re.compile(r"(snapshots|muteGroups|soloGroups|faderGroups)/([1-8])/1")


def paged(address):
    return address in DIRECT or PAGE.fullmatch(address) is not None


def strips(st, dev, mode, kind):
    """The physical channels at the left of each fader, including gaps at high rates."""
    present = dev.channels(kind, mode)
    if kind == "out":
        return [c for c in present if c % 2 == 0]
    return [c for c in present if not (c % 2 and osc._linked(st, kind, c, present))]


def db_text(db):
    return "-oo" if db is None or db <= -65 else f"{db:.1f}"


@dataclass
class View:
    size: int = 8
    page: int = 1
    kind: str = "in"
    start: int = 0
    offset: int = 0
    pair: int = 0
    left: bool = True
    right: bool = True
    refresh: bool = True
    selection: set = field(default_factory=set)
    groups: set = field(default_factory=set)

    def _bank(self, st, dev, mode):
        channels = strips(st, dev, mode, self.kind)
        outputs = strips(st, dev, mode, "out")
        if self.selection:
            # Linking a pair or changing sample rate can remove a selected strip.
            self.selection.intersection_update(model.strip_key(self.kind, c // 2 if self.kind == "out" else c)
                                               for c in channels)
        if 2 * self.pair not in outputs:
            self.pair = outputs[0] // 2 if outputs else 0
        self.start = max(0, min(self.start, len(channels) - self.size))
        self.offset = max(0, min(self.offset, self.size - 1, len(channels) - self.start - 1))
        return channels

    def _focus(self, index, count):
        self.start = max(0, min(index, count - self.size))
        self.offset = index - self.start

    def _volume(self, st, dev, mode, c, path, value):
        # The controller's submix and temporary group are independent of the window's.
        key = model.strip_key(self.kind, c // 2 if self.kind == "out" else c)
        if key in self.selection:
            groups = dict.fromkeys(self.selection, 1)
        else:
            groups = {k: g for k, g in st["groups"].items() if g in self.groups}
        local = dict(st, selected=self.pair, strip_submix={}, groups=groups)
        before = {k: model.get_strip_db(local, k) for k in [key, *model.group_members(local, key)]}
        result = osc.apply(st, dev, mode, path + "/faderlin", [value])
        if result.kind == "changed":
            model.group_follow(local, key, before[key], model.get_strip_db(local, key))
            if st["trim"]:
                for k, old in before.items():
                    model.trim_sends(local, k, old, model.get_strip_db(local, k))
        return result

    def apply(self, st, dev, mode, cue, address, args):
        """Navigation changes this view only. Mixer actions use the same results as Global OSC."""
        value = osc._number(args)
        match = PAGE.fullmatch(address)
        if match:
            page, name = int(match[1]), match[2]
            if self.page != page or not name:
                self.page, self.refresh = page, True
                if page == 4 and self.kind != "out":
                    self.kind, self.start, self.offset = "out", 0, 0
            if not name or value is None:
                return IGNORED
        elif address in DIRECT:
            if value is None or not value.is_integer():
                return IGNORED
            name = address
        else:
            return IGNORED

        press = value >= 0.5
        if self.page in (1, 2) and name in BUSES and press:
            if self.kind != BUSES[name]:
                self.selection.clear()
                self.kind, self.start, self.offset = BUSES[name], 0, 0
            self.refresh = True
            return IGNORED
        channels = self._bank(st, dev, mode)
        if name in DIRECT:
            n = int(value)
            if name == "/setSubmix" and n in dev.channels("out", mode):
                self.pair = n // 2
            elif name == "/setBankStart" and n in channels:
                self._focus(channels.index(n), len(channels))
            elif name == "/setOffsetInBank" and 0 <= n < min(self.size, len(channels) - self.start):
                self.offset = n
            else:
                return IGNORED
            self.refresh = True
            return IGNORED
        if name in ("bank+", "bank-", "track+", "track-") and press and channels:
            step = 1 if name.endswith("+") else -1
            if self.page == 1:
                self.start += step * (self.size if name.startswith("bank") else 1)
                self._bank(st, dev, mode)
            elif self.page in (2, 4) and name.startswith("track"):
                i = max(0, min(len(channels) - 1, self.start + self.offset + step))
                self.start = min(i, max(self.start, i - self.size + 1))
                self.offset = i - self.start
            self.refresh = True
            return IGNORED

        cr = control_room.control_room(st)
        if self.page in (1, 3) and name in ("globalMute", "globalSolo"):
            return Result(name) if press else IGNORED
        if self.page == 1:
            if name in SWITCHES and press:
                path = "/controlroom/" + SWITCHES[name]
                return osc.apply(st, dev, mode, path, [not cr[osc.CONTROL_ROOM[path]]])
            if name == "mainRecall" and press:
                return Result("mainRecall")
            if name == "trim" and press:
                return Result("trim")
            if name == "mastervolume":
                return osc.apply(st, dev, mode, f"/output/{2 * cr['main']}/faderlin", [value])
            m = STRIP.fullmatch(name)
            if not m:
                return IGNORED
            slot, name = int(m[2]) - 1, m[1].split("/")[0]
            if slot >= self.size or self.start + slot >= len(channels):
                return IGNORED
            c = channels[self.start + slot]
        elif self.page == 3:
            m = GROUP.fullmatch(name)
            if m and press:
                if m[1] == "snapshots":
                    return Result("recall", 8 - int(m[2]))
                if int(m[2]) <= 4:
                    group = 5 - int(m[2])
                    if m[1] == "faderGroups":
                        self.groups.symmetric_difference_update([group])
                        return IGNORED
                    return Result("group", (m[1][:-6], group))
            return osc_effects.apply(self, st, dev, None, name, value)
        elif channels:
            c = channels[self.start + self.offset]
            if self.page == 4:
                if name in ("leftChannel", "rightChannel") and press:
                    if name == "leftChannel":
                        self.left = not self.left
                        self.right |= not self.left
                    else:
                        self.right = not self.right
                        self.left |= not self.right
                    self.refresh = True
                    return IGNORED
                return osc_effects.apply(self, st, dev, c, name, value)
        else:
            return IGNORED

        kind = self.kind
        output = kind == "out"
        bus = f"/{osc.BUS_NAMES[kind]}/{c}"
        mix = bus if output else f"/mix/{osc.MIX_SEGS[kind]}/{c}/{2 * self.pair}"
        if name == "volume":
            return self._volume(st, dev, mode, c, mix, value)
        if name == "select":
            key = model.strip_key(kind, c // 2 if output else c)
            if press:
                self.selection.add(key)
            else:
                self.selection.discard(key)
            return IGNORED
        if name in ("micgain", "gain", "gainRight", "phase", "phaseRight", "width"):
            return osc_effects.channel_change(st, dev, kind, c, name, value)
        if name == "pan" and not output:
            for ch in osc._source_channels(st, kind, c, dev.channels(kind, mode)):
                st["sends"][kind][ch][model.submix_of(st, self.pair)][1] = round(
                    max(-1, min(1, value * 2 - 1)), 3)
            return Result("pan", kind)
        if self.page == 2 and not press and name in ("mute", "solo", "cue", "stereo"):
            return IGNORED
        if name == "mute":
            old = st["out"][c // 2]["mute"] if output else st["mute"][kind][c]
            return osc.apply(st, dev, mode, bus + "/mute", [not old if self.page == 2 else press])
        if name == "solo":
            if output:
                if press:
                    self.pair, self.refresh = c // 2, True
                return IGNORED
            on = not st["solo"][kind][c] if self.page == 2 else press
            return osc.apply(st, dev, mode, mix + "/solo", [on])
        if name == "cue" and output:
            active = cue == c // 2
            on = not active if self.page == 2 else press
            if on != active:
                return Result("cue", (c // 2, on))
        if self.page == 2:
            if name == "stereo" and not output:
                return osc.apply(st, dev, mode, bus + "/stereo", [not st["stereo"][kind][c // 2]])
            return osc_effects.apply(self, st, dev, c, name, value)
        return IGNORED

    def visible(self, st, dev, mode):
        channels = self._bank(st, dev, mode)
        if self.page == 1:
            return [(str(i + 1), c) for i, c in enumerate(channels[self.start:self.start + self.size])]
        if self.page in (2, 4) and channels:
            return [("", channels[self.start + self.offset])]
        return []

    def snapshot(self, st, dev, mode, cue):
        prefix = f"/{self.page}/"
        cr = control_room.control_room(st)
        visible = dict(self.visible(st, dev, mode))
        s = {}
        if self.page in (1, 3):
            s.update(globalMute=model.any_mute(st), globalSolo=model.any_solo(st))
        if self.page in (1, 2):
            s.update({name: self.kind == k for name, k in BUSES.items()})
            s["labelSubmix"] = osc._source_label(st, dev, "out", 2 * self.pair, mode, True)
        if self.page == 1:
            main = cr["main"]
            db = st["out"][main]["gain"] if main >= 0 else None
            s.update(mastervolume=osc.db_to_faderlin(db), mastervolumeVal=db_text(db),
                     mastername=osc._source_label(st, dev, "out", 2 * main, mode, True)
                     if main >= 0 and 2 * main in dev.channels("out", mode) else "", trim=st["trim"])
            for name, suffix in SWITCHES.items():
                s[name] = cr[osc.CONTROL_ROOM["/controlroom/" + suffix]]
        if self.page == 3:
            for i in range(8):
                s[f"snapshots/{8-i}/1"] = st.get("active_slot") == i
            for i, group in enumerate(st["mute_groups"]):
                s[f"muteGroups/{4-i}/1"] = group["on"]
                s[f"faderGroups/{4-i}/1"] = i + 1 in self.groups
                members = [model.parse_key(k) for k, g in st["solo_groups"].items() if g == i + 1]
                s[f"soloGroups/{4-i}/1"] = bool(members) and all(st["solo"][k][c] for k, c in members)
        if self.page == 4:
            s.update(leftChannel=self.left, rightChannel=self.right)
        if self.page in (2, 3, 4):
            s.update(osc_effects.snapshot(self, st, dev, visible.get("")))
        slots = [str(n + 1) for n in range(self.size)] if self.page == 1 else list(visible)
        for slot in slots:
            c = visible.get(slot)
            output = self.kind == "out"
            stereo = c is not None and (output or osc._linked(st, self.kind, c, dev.channels(self.kind, mode)))
            s["trackname" + slot] = osc._source_label(st, dev, self.kind, c, mode, stereo) if c is not None else ""
            if self.page == 4:
                continue
            db, pan, mute, solo, listen = None, 0, False, False, False
            if c is not None:
                if output:
                    db, mute = st["out"][c // 2]["gain"], st["out"][c // 2]["mute"]
                    solo, listen = self.pair == c // 2, cue == c // 2
                else:
                    db, pan = st["sends"][self.kind][c][model.submix_of(st, self.pair)]
                    mute, solo = st["mute"][self.kind][c], st["solo"][self.kind][c]
            s["volume" + slot] = osc.db_to_faderlin(db)
            s["volume" + slot + "Val"] = db_text(db)
            s["pan" + slot] = (pan + 1) / 2
            suffix = "/1/" + slot if slot else ""
            s["mute" + suffix], s["solo" + suffix], s["cue" + suffix] = mute, solo, listen
            if slot:
                s["select" + suffix] = (c is not None and
                                        model.strip_key(self.kind, c // 2 if output else c) in self.selection)
            s.update(osc_effects.channel_state(st, dev, self.kind, c, slot))
            if not slot:
                s["stereo"] = stereo
                s["panVal"] = ("L" if pan < 0 else "R") + str(round(abs(pan) * 100)) if pan else "C"
        return {prefix + k: float(v) if isinstance(v, bool) else v for k, v in s.items()}

    def levels(self, st, dev, mode, peaks):
        """Map physical peak readings to the faders on the current page."""
        if self.page not in (1, 2):
            return {}
        out = {}
        visible = dict(self.visible(st, dev, mode))
        slots = [str(i + 1) for i in range(self.size)] if self.page == 1 else [""]
        for slot in slots:
            c = visible.get(slot)
            stereo = c is not None and (self.kind == "out" or osc._linked(
                st, self.kind, c, dev.channels(self.kind, mode)))
            for side in ("Left", "Right"):
                ch = c + 1 if side == "Right" and stereo else c
                db = peaks.get(f"/level/{osc.LEVEL_SEGS[self.kind]}/{ch}", osc.LEVEL_FLOOR_DB)
                key = f"/{self.page}/level{slot}{side}"
                out[key] = max(0.0, min(1.0, (db + 90) / 90))
                out[key + "Val"] = f"{db:.1f}" if db > osc.LEVEL_FLOOR_DB else "-oo"
        return out
