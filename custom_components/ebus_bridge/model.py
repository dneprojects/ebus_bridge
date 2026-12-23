"""Parsen der ebusd-HTTP-JSON in Feld-Deskriptoren + Geräte-Metadaten.

JSON:  { "<circuit>": { "messages": {
           "<key>": { "name":.., "write":bool, "passive":bool,
                      "fields":    { "<field>": {"name":.., "value":..} },
                      "fielddefs": [ {"name":.., "type":.., "unit":.., "values":{..}} ] } } },
         "global": {..} }
Read-/Write-Nachricht: gleicher `name`, Write-Key hat "-w"-Suffix.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, NamedTuple

# Pseudo-Kreise, die keine echten Geräte sind
_SKIP_CIRCUITS = {"global", "broadcast", "general", "memory", "scan"}
# Feldnamen, die eine Scan-/Ident-Nachricht ausmachen (-> Geräte-Metadaten statt Entity)
_IDENT_FIELDS = {"mf", "id", "sw", "hw"}

_TYPE_BOUNDS: dict[str, tuple[float, float, float]] = {
    "UCH": (0, 254, 1), "SCH": (-127, 127, 1),
    "UIN": (0, 65534, 1), "SIN": (-32767, 32767, 1),
    "ULG": (0, 4294967294, 1), "SLG": (-2147483647, 2147483647, 1),
    "BCD": (0, 99, 1),
    "D1B": (-127, 127, 1), "D1C": (0, 100, 0.5),
    "D2B": (-128, 127, 0.1), "D2C": (-2048, 2047, 0.1),
    "EXP": (-3000, 3000, 0.1), "EXP2": (-3000, 3000, 0.1),
    "FLT": (-32.767, 32.767, 0.001), "FLR": (-32.767, 32.767, 0.001),
}


class FieldDesc(NamedTuple):
    circuit: str
    message: str
    field: str
    label: str
    unit: str | None
    values: dict[str, str] | None
    numeric: bool
    min_value: float | None
    max_value: float | None
    step: float | None
    writable: bool
    passive: bool = False  # aus einer passiv mitgehörten Kommando-Nachricht

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.circuit, self.message, self.field)

    @property
    def uid(self) -> str:
        return f"{self.circuit}_{self.message}_{self.field}".lower()


def _basetype(type_str: str | None) -> str:
    return (type_str or "").split(":", 1)[0].strip().upper()


def _skip_circuit(circuit: str) -> bool:
    c = circuit.lower()
    return c in _SKIP_CIRCUITS or c.startswith("scan")


def _field_names(msg: dict) -> set[str]:
    return {(fd.get("name") or "").lower() for fd in msg.get("fielddefs", [])}


def _is_ident(msg: dict) -> bool:
    names = _field_names(msg)
    return "mf" in names or _IDENT_FIELDS.issubset(names)


def _messages(cdata: Any) -> dict:
    """Gibt das messages-Dict zurück (im 'global'-Block ist messages ein int!)."""
    if isinstance(cdata, dict):
        messages = cdata.get("messages")
        if isinstance(messages, dict):
            return messages
    return {}


def _iter_messages(data: dict[str, Any]):
    for circuit, cdata in data.items():
        if _skip_circuit(circuit):
            continue
        for msg in _messages(cdata).values():
            if isinstance(msg, dict):
                yield circuit, msg


def _real_fields(msg: dict) -> list[dict]:
    return [
        fd for fd in msg.get("fielddefs", [])
        if fd.get("name") and _basetype(fd.get("type")) != "IGN" and "value" not in fd
    ]


def parse_definitions(data: dict[str, Any]) -> list[FieldDesc]:
    # Schreibbar ist nur, wer als Write-Nachricht GENAU EIN Feld hat. Mehrfeld-
    # Kommandos (z. B. SetMode) lassen sich nicht feldweise schreiben -> read-only.
    writable: set[tuple[str, str]] = set()
    passive_msgs: set[tuple[str, str]] = set()
    for circuit, msg in _iter_messages(data):
        if _is_ident(msg):
            continue
        name = msg.get("name")
        if msg.get("passive"):
            passive_msgs.add((circuit, name))
        if msg.get("write") and len(_real_fields(msg)) <= 1:
            writable.add((circuit, name))

    seen: set[tuple[str, str, str]] = set()
    out: list[FieldDesc] = []
    for circuit, msg in _iter_messages(data):
        if _is_ident(msg):
            continue
        name = msg.get("name")
        real = _real_fields(msg)
        multi = len(real) > 1
        is_passive = (circuit, name) in passive_msgs
        for fd in real:
            fname = fd["name"]
            key = (circuit, name, fname)
            if key in seen:
                continue
            seen.add(key)
            btype = _basetype(fd.get("type"))
            values = fd.get("values") or None
            lo, hi, step = _TYPE_BOUNDS.get(btype, (None, None, None))
            # Divisor in die Schrittweite falten: ein UIN/SCH mit Divisor 10 hat
            # real 0,1er-Auflösung (z. B. COP, aktuelle Leistung, Tageserträge) und
            # soll 1 Nachkommastelle zeigen. Nur bei Ganzzahl-Typen (Schritt >= 1);
            # Festkomma/Float bringen ihre Auflösung schon im Basis-Schritt mit,
            # und ein reiner Umrechnungs-Divisor (W->kW) soll dort keine Stellen
            # erzwingen. Faktoren (Divisor < 0) machen gröber -> keine Stellen.
            divisor = fd.get("divisor")
            if step and step >= 1 and isinstance(divisor, (int, float)) and divisor > 1:
                lo = lo / divisor if lo is not None else None
                hi = hi / divisor if hi is not None else None
                step = step / divisor
            if fd.get("unit") == "°C":
                # realistische Heizungs-Spanne; erlaubt Außen-/Sollwerte < 0 °C
                lo, hi, step = -60, 150, 0.5
            out.append(FieldDesc(
                circuit=circuit, message=name, field=fname,
                label=name if not multi else f"{name} {fname}",
                unit=fd.get("unit") or None, values=values,
                numeric=values is None and btype in _TYPE_BOUNDS,
                min_value=lo, max_value=hi, step=step,
                writable=(circuit, name) in writable,
                passive=is_passive,
            ))
    return out


def parse_values(data: dict[str, Any]) -> dict[tuple[str, str, str], Any]:
    values: dict[tuple[str, str, str], Any] = {}
    for circuit, msg in _iter_messages(data):
        if _is_ident(msg):
            continue
        # Reine Write-Nachrichten haben keinen Wert; passiv mitgehörte Kommandos
        # (u/uw, z. B. SetMode) dagegen schon -> die wollen wir sehen.
        if msg.get("write") and not msg.get("passive"):
            continue
        name = msg.get("name")
        for fkey, fval in (msg.get("fields") or {}).items():
            if isinstance(fval, dict):
                fname = fval.get("name") or fkey
                values[(circuit, name, fname)] = fval.get("value")
    return values


def parse_decode_errors(data: dict[str, Any]) -> set[tuple[str, str]]:
    """(Kreis, Nachricht) aller Nachrichten mit `decodeerror` in der Antwort.

    Antwort empfangen, passt aber nicht zur CSV-Definition. Deterministisch (tritt
    bei falscher Definition jeden Zyklus auf), daher als Signal fürs Aussortieren
    geeignet -- anders als ein Timeout, der keinen decodeerror erzeugt.
    """
    errs: set[tuple[str, str]] = set()
    for circuit, msg in _iter_messages(data):
        if _is_ident(msg):
            continue
        name = msg.get("name")
        if name and msg.get("decodeerror"):
            errs.add((circuit, name))
    return errs


def parse_ages(data: dict[str, Any]) -> dict[tuple[str, str], int]:
    """`lastup` je Nachricht (Unix-Zeit aus ebusd; nur bei `?verbose` enthalten).

    Damit erkennt die Integration selbst, welche Werte der Bus ohnehin frisch
    hält (fremde Master, die ebusd passiv mithört) und welche verharzt sind.
    """
    ages: dict[tuple[str, str], int] = {}
    for circuit, msg in _iter_messages(data):
        if msg.get("write") or _is_ident(msg):
            continue
        name = msg.get("name")
        lastup = msg.get("lastup")
        if name and isinstance(lastup, int):
            ages[(circuit, name)] = lastup
    return ages


def passive_keys(fields: list[FieldDesc]) -> set[tuple[str, str]]:
    """(Kreis, Nachricht) aller nur passiv mitgehörten Kommandos (z. B. SetMode)."""
    return {(d.circuit, d.message) for d in fields if d.passive}


def stale_keys(
    ages: dict[tuple[str, str], int],
    limit: int,
    skip: Callable[[tuple[str, str]], bool],
) -> list[tuple[str, str]]:
    """Schon gelesene Nachrichten mit `lastup` älter als `limit`, älteste zuerst.

    Bezug ist ebusds eigene Uhr (jüngster `lastup`). Nie gelesene (`lastup <= 0`)
    zählen nicht -- die liest `unread_keys` mit Versuchsgrenze.
    """
    read = {key: lastup for key, lastup in ages.items() if lastup > 0}
    if not read:
        return []
    now = max(read.values())
    stale = [(k, t) for k, t in read.items() if now - t > limit and not skip(k)]
    stale.sort(key=lambda item: item[1])
    return [key for key, _ in stale]


def unread_keys(
    fields: list[FieldDesc],
    ages: dict[tuple[str, str], int],
    skip: Callable[[tuple[str, str]], bool],
) -> list[tuple[str, str]]:
    """Lesbare Nachrichten, die ebusd noch nie gelesen hat (`lastup` fehlt oder <= 0).

    Mit `lastup`-Eintrag ist es eine Lese-Nachricht -> auch `r;w`-Register.
    Ohne Eintrag kann eine schreibbare Nachricht reine Schreibnachricht sein
    -> nicht. Passive Kommandos nie (aktiver Read: "ERR: end of input reached").
    """
    out: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for desc in fields:
        key = (desc.circuit, desc.message)
        if key in seen or desc.passive:
            continue
        seen.add(key)
        lastup = ages.get(key)
        if lastup is None and desc.writable:
            continue
        if (lastup or 0) <= 0 and not skip(key):
            out.append(key)
    return out


class WaterHeaterSpec(NamedTuple):
    circuit: str
    target: FieldDesc
    current: FieldDesc | None
    opmode: FieldDesc | None
    target_settable: bool
    # set when reading and writing use different messages (Mode / SetMode)
    target_write: FieldDesc | None = None
    opmode_write: FieldDesc | None = None
    # the tile only exists while this field reports `kind_value`
    kind: FieldDesc | None = None
    kind_value: str | None = None
    step: float | None = None
    hidden: tuple[str, ...] = ()  # mode labels that are shown but not offered


# Vaillant-WW-Registersätze: (Sollwert, Ist-Kandidaten, Betriebsart-Kandidaten)
_HWC_SETS: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    # sensoCOMFORT / VRC 700 (b524) und VRC 470/450/430/392 (b509)
    ("HwcTempDesired", ("HwcStorageTemp", "DisplayedHwcStorageTemp"), ("HwcOpMode", "HwcOPMode")),
)

# Circuits of the B504/B505 family (ebusd hwcmode.inc / mcmode.inc: geoTHERM,
# zeoTHERM, auroMATIC, calorMATIC 630, VR 60 ...): values come from `Mode` and
# `Status`, writes go to single-field `Set...` messages. What a circuit is (hot
# water, circulation, mixer ...) is a run-time value, `Mode.mctype`.
_MODE_MSG, _STATUS_MSG = "Mode", "Status"
_SET_TEMP_MSG, _SET_MODE_MSG = "SetTempDesired", "SetMode"
_KIND_FIELD = "mctype"
_MODE_HIDDEN = ("disabled",)  # set by the device configuration, not a user choice


def _by_field(fields: list[FieldDesc]) -> dict[tuple[str, str, str], FieldDesc]:
    return {d.key: d for d in fields if not d.passive}


def _single_write(fields: list[FieldDesc], circuit: str, message: str) -> FieldDesc | None:
    descs = [d for d in fields if (d.circuit, d.message) == (circuit, message)]
    if len(descs) == 1 and descs[0].writable and not descs[0].passive:
        return descs[0]
    return None


def spec_active(spec: Any, values: dict[tuple[str, str, str], Any]) -> bool | None:
    """Whether the circuit is of the kind the spec is for; None while unknown."""
    kind = getattr(spec, "kind", None)
    if kind is None:
        return True
    value = values.get(kind.key)
    return None if value is None else value == spec.kind_value


def _pick(descs: list[FieldDesc]) -> FieldDesc:
    return next((d for d in descs if d.field == "temp"), descs[0])


def _mode_water_heater(fields: list[FieldDesc], circuit: str) -> WaterHeaterSpec | None:
    by_field = _by_field(fields)
    target = by_field.get((circuit, _MODE_MSG, "temp"))
    opmode = by_field.get((circuit, _MODE_MSG, "hwcmode"))
    kind = by_field.get((circuit, _MODE_MSG, _KIND_FIELD))
    # `temp_1` only exists with unique field names; with duplicate names ebusd
    # numbers the fields and they cannot be told apart
    current = by_field.get((circuit, _STATUS_MSG, "temp_1"))
    if not (target and opmode and kind and current):
        return None
    set_temp = _single_write(fields, circuit, _SET_TEMP_MSG)
    set_mode = _single_write(fields, circuit, _SET_MODE_MSG)
    if set_mode is not None and not set_mode.values:
        set_mode = None
    return WaterHeaterSpec(
        circuit, target, current, opmode, set_temp is not None,
        target_write=set_temp, opmode_write=set_mode,
        kind=kind, kind_value="hwc", step=1, hidden=_MODE_HIDDEN)


def water_heater_specs(fields: list[FieldDesc]) -> list[WaterHeaterSpec]:
    """Ein water_heater je Kreis, der einen bekannten Vaillant-WW-Registersatz hat."""
    by_msg: dict[tuple[str, str], list[FieldDesc]] = {}
    for desc in fields:
        if not desc.passive:
            by_msg.setdefault((desc.circuit, desc.message), []).append(desc)

    def find(circuit: str, names: tuple[str, ...]) -> FieldDesc | None:
        for name in names:
            descs = by_msg.get((circuit, name))
            if descs:
                return _pick(descs)
        return None

    out: list[WaterHeaterSpec] = []
    for circuit in sorted({c for c, _ in by_msg}):
        for target_name, currents, modes in _HWC_SETS:
            target = find(circuit, (target_name,))
            if target is None or not target.writable:
                continue  # ohne schreibbaren Sollwert kein sinnvolles water_heater
            out.append(WaterHeaterSpec(
                circuit, target, find(circuit, currents), find(circuit, modes), True))
            break
        else:
            spec = _mode_water_heater(fields, circuit)
            if spec is not None:
                out.append(spec)
    return out


class ClimateSpec(NamedTuple):
    circuit: str
    zone: int
    target: FieldDesc  # schreibbarer Sollwert
    current: FieldDesc | None
    opmode: FieldDesc | None  # schreibbar, mit Werte-Tabelle
    setpoint: FieldDesc | None  # gerade wirksamer Sollwert (Anzeige)
    off: str | None
    auto: str | None
    heat: str | None
    target_manual_only: bool  # Sollwert gilt nur im manuellen Heizbetrieb
    # set when reading and writing use different messages (Mode / SetMode)
    target_write: FieldDesc | None = None
    opmode_write: FieldDesc | None = None
    # the thermostat only exists while this field reports `kind_value`
    kind: FieldDesc | None = None
    kind_value: str | None = None
    step: float = 0.5
    hidden: tuple[str, ...] = ()  # mode labels that are shown but not offered
    label: str | None = None  # entity name; default "Heizkreis <zone>"


# Vaillant-Zonen-Registersätze: (Sollwert, Ist, Betriebsart, wirksamer Sollwert,
# Werte für aus/auto/heizen (None: nach Label off/auto/day), Sollwert nur manuell)
_ZONE_SETS: tuple[tuple[str, str, str, str | None, tuple[str, str, str] | None, bool], ...] = (
    # sensoCOMFORT / VRC 700 (b524)
    ("Z{n}DayTemp", "Z{n}RoomTemp", "Z{n}OpMode", None, None, False),
    # VRC 470/450/370: "on" = Tagsollwert dauernd, "night" = Absenkung (Preset),
    # "summer" = Heizung aus; der Tagsollwert gilt auch im Zeitprogramm
    ("Hc{n}DayTemp", "DisplayedRoomTemp", "Hc{n}OPMode", "DisplayedHc{n}RoomTempDesired",
     ("summer", "auto", "on"), False),
    # VRC 430/392: der Sollwert gilt nur im manuellen Betrieb
    ("Hc{n}ManualOPRoomTempDesired", "DisplayedRoomTemp", "Hc{n}OPMode",
     "DisplayedHc{n}RoomTempDesired", ("off", "auto", "manual"), True),
)


def climate_specs(fields: list[FieldDesc]) -> list[ClimateSpec]:
    """Ein Thermostat je Zone, die einen bekannten Vaillant-Registersatz hat."""
    by_msg: dict[tuple[str, str], FieldDesc] = {}
    for desc in fields:
        if not desc.passive:
            by_msg.setdefault((desc.circuit, desc.message), desc)

    out: list[ClimateSpec] = []
    taken: set[tuple[str, int]] = set()
    for target_t, current_t, mode_t, setpoint_t, roles, manual_only in _ZONE_SETS:
        rx = re.compile("^" + re.escape(target_t).replace(re.escape("{n}"), r"(\d+)") + "$")
        for (circuit, message), target in sorted(by_msg.items()):
            match = rx.match(message)
            if not match or not target.writable:
                continue  # ohne schreibbaren Sollwert kein Thermostat
            n = int(match.group(1))
            if (circuit, n) in taken:
                continue
            op = by_msg.get((circuit, mode_t.format(n=n)))
            op = op if (op and op.writable and op.values) else None
            if roles is not None and op is None:
                continue  # Hc-Sollwerte ohne Betriebsart (z. B. Mischermodul) sind keine Zone
            labels = list((op.values or {}).values()) if op else []
            if roles is None:
                low = {v.lower(): v for v in labels}
                off, auto = low.get("off"), low.get("auto")
                rest = [v for v in labels if v.lower() not in ("off", "auto")]
                heat = low.get("day") or (rest[0] if rest else None)
            else:
                off, auto, heat = (r if r in labels else None for r in roles)
            setpoint = by_msg.get((circuit, setpoint_t.format(n=n))) if setpoint_t else None
            taken.add((circuit, n))
            out.append(ClimateSpec(
                circuit, n, target, by_msg.get((circuit, current_t.format(n=n))), op,
                setpoint, off, auto, heat, manual_only))
    zoned = {circuit for circuit, _ in taken}
    for circuit in sorted({d.circuit for d in fields} - zoned):
        spec = _mode_climate(fields, circuit)
        if spec is not None:
            out.append(spec)
    return out


def _mode_climate(fields: list[FieldDesc], circuit: str) -> ClimateSpec | None:
    """Mixer circuit of the B504/B505 family: room setpoint and mode, no room sensor."""
    by_field = _by_field(fields)
    target = by_field.get((circuit, _MODE_MSG, "tempdesired"))
    opmode = by_field.get((circuit, _MODE_MSG, "mcmode"))
    kind = by_field.get((circuit, _MODE_MSG, _KIND_FIELD))
    set_temp = _single_write(fields, circuit, _SET_TEMP_MSG)
    if not (target and opmode and kind and set_temp):
        return None  # no thermostat without a writable setpoint
    set_mode = _single_write(fields, circuit, _SET_MODE_MSG)
    labels = set((set_mode.values or {}).values()) if set_mode else set()
    off, auto, heat = (r if r in labels else None for r in ("off", "auto", "on"))
    return ClimateSpec(
        circuit, 1, target, None, opmode, None, off, auto, heat, False,
        target_write=set_temp, opmode_write=set_mode if labels else None,
        # a "fixed" circuit takes a flow temperature here, not a room setpoint
        kind=kind, kind_value="mixer", step=1, hidden=_MODE_HIDDEN, label="Heizkreis")


def _extract_ident(fields: dict) -> dict[str, str]:
    def _val(target: str):
        for fkey, fval in fields.items():
            if isinstance(fval, dict) and (fval.get("name") or fkey).lower() == target:
                return fval.get("value")
        return None

    info: dict[str, str] = {}
    if _val("mf"):
        info["manufacturer"] = str(_val("mf"))
    if _val("id"):
        info["model"] = str(_val("id"))
    if _val("sw") is not None:
        info["sw"] = str(_val("sw"))
    if _val("hw") is not None:
        info["hw"] = str(_val("hw"))
    return info


def parse_device_meta(data: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Scan-Ident (MF/ID/SW/HW, unter Scan.NN-Kreisen) je Adresse -> echter Kreis.

    Zuordnung über die Zieladresse `zz`: Scan-Nachricht mit zz==N wird dem echten
    Kreis zugeordnet, dessen Nachrichten dieselbe zz haben.
    """
    # 1) Adresse -> Metadaten (Ident-Nachrichten, egal in welchem Kreis)
    by_addr: dict[int, dict[str, str]] = {}
    for cdata in data.values():
        for msg in _messages(cdata).values():
            if not isinstance(msg, dict) or not _is_ident(msg):
                continue
            addr = msg.get("zz")
            info = _extract_ident(msg.get("fields") or {})
            if addr is not None and info:
                by_addr.setdefault(addr, {}).update(info)

    # 2) echter Kreis -> Adresse (zz einer echten Nachricht)
    result: dict[str, dict[str, str]] = {}
    for circuit, cdata in data.items():
        if _skip_circuit(circuit):
            continue
        for msg in _messages(cdata).values():
            if isinstance(msg, dict) and not _is_ident(msg) and msg.get("zz") is not None:
                addr = msg["zz"]
                if addr in by_addr:
                    result[circuit] = by_addr[addr]
                break
    return result


_BOOL_ON = {"on", "yes", "true"}
_BOOL_OFF = {"off", "no", "false"}


def writable_control(desc: FieldDesc) -> bool:
    """True, wenn ein schreibbares Feld von number/select/switch bedient wird.

    Nur numerische (number) oder Enum-/Binär-Felder (select/switch) lassen sich
    sinnvoll schreiben. Schreibbare Text-/Datums-/Hex-Felder passen in keine
    dieser Plattformen -> sie werden read-only als Sensor gezeigt (sonst gäbe es
    für sie gar keine Entität, z. B. die Zonen-Kurzbezeichnung).
    """
    return desc.writable and (desc.numeric or bool(desc.values))


def is_error_status(desc: FieldDesc) -> bool:
    """Fehlerspeicher-Feld der Vaillant-`Currenterror`-Nachricht.

    Ein leerer Fehlerplatz liefert keinen Wert (None) -> die Entitaet waere sonst
    dauerhaft "nicht verfuegbar". Solche Felder sollen als Status IMMER sichtbar
    sein und leer als "ok" (kein Fehler) anzeigen; bei echter Stoerung den Code.
    """
    return desc.message.lower() == "currenterror"


def is_binary(desc: FieldDesc) -> bool:
    """True, wenn das Feld eine reine On/Off-Enum ist (-> binary_sensor statt sensor)."""
    if not desc.values:
        return False
    names = {str(v).lower() for v in desc.values.values()}
    return bool(names) and names <= (_BOOL_ON | _BOOL_OFF)


def value_is_on(value: object) -> bool | None:
    if value is None:
        return None
    return str(value).lower() in _BOOL_ON


def bool_tokens(desc: FieldDesc) -> tuple[str, str]:
    """(on_token, off_token) aus der values-Map einer binären Nachricht.

    Namen werden im Original geschrieben (ebusd akzeptiert den Namen beim write).
    """
    on_token, off_token = "on", "off"
    for name in (desc.values or {}).values():
        low = str(name).lower()
        if low in _BOOL_ON:
            on_token = name
        elif low in _BOOL_OFF:
            off_token = name
    return on_token, off_token


# Bus-/Adapter-Diagnose aus dem globalen ebusd-Abschnitt.
_GLOBAL_KEYS = {
    "version", "signal", "symbolrate", "maxsymbolrate", "reconnects",
    "masters", "qq", "messages",
    "minarbitrationmicros", "maxarbitrationmicros",
    "minsymbollatency", "maxsymbollatency",
}


def parse_global(data: dict[str, Any]) -> dict[str, Any]:
    """Skalare aus dem `global`-Abschnitt (Signal, Rate, Timing …)."""
    g = data.get("global")
    if not isinstance(g, dict):
        return {}
    return {k: v for k, v in g.items() if k in _GLOBAL_KEYS}
