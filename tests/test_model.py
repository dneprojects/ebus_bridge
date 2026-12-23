"""Unit-Tests für model.py (HA-frei, direkt per Pfad geladen)."""
import importlib.util
from pathlib import Path

_MODEL_PATH = (
    Path(__file__).resolve().parents[1]
    / "custom_components" / "ebus_bridge" / "model.py"
)
_spec = importlib.util.spec_from_file_location("ebus_model", _MODEL_PATH)
model = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(model)


SAMPLE = {
    "ctlv3": {
        "messages": {
            "Hc1HeatCurve": {
                "name": "Hc1HeatCurve", "write": False, "zz": 21,
                "fields": {"value": {"value": 0.8}},
                "fielddefs": [{"name": "value", "type": "EXP", "unit": ""}],
            },
            "Hc1HeatCurve-w": {
                "name": "Hc1HeatCurve", "write": True, "zz": 21,
                "fielddefs": [{"name": "value", "type": "EXP", "unit": ""}],
            },
            "Hc1MinFlowTempDesired": {
                "name": "Hc1MinFlowTempDesired", "write": False, "zz": 21,
                "fields": {"value": {"value": 30.0, "unit": "°C"}},
                "fielddefs": [{"name": "value", "type": "UIN", "unit": "°C"}],
            },
            "PumpMode": {
                "name": "PumpMode", "write": False, "zz": 21,
                "fields": {"value": {"value": "off"}},
                "fielddefs": [
                    {"name": "value", "type": "UCH", "values": {"0": "off", "1": "on"}}
                ],
            },
            "Status01": {
                "name": "Status01", "write": False, "zz": 21,
                "fields": {"flow": {"value": 40.0}, "ret": {"value": 35.0}},
                "fielddefs": [
                    {"name": "ign", "type": "IGN"},
                    {"name": "flow", "type": "UIN", "unit": "°C"},
                    {"name": "ret", "type": "UIN", "unit": "°C"},
                ],
            },
        }
    },
    "scan.15": {
        "messages": {
            "id": {
                "name": "scan.15 id", "write": False, "zz": 21,
                "fields": {
                    "mf": {"value": "Vaillant"}, "id": {"value": "CTLV3"},
                    "sw": {"value": "1.2"}, "hw": {"value": "3.4"},
                },
                "fielddefs": [
                    {"name": "mf"}, {"name": "id"}, {"name": "sw"}, {"name": "hw"},
                ],
            }
        }
    },
    "global": {"messages": 605, "signal": True, "version": "26.1", "access": "*"},
}


def _by_key(descs):
    return {d.key: d for d in descs}


def test_parse_values_reads_only():
    values = model.parse_values(SAMPLE)
    assert values[("ctlv3", "Hc1HeatCurve", "value")] == 0.8
    assert values[("ctlv3", "Hc1MinFlowTempDesired", "value")] == 30.0
    assert values[("ctlv3", "PumpMode", "value")] == "off"
    # Ident- und Scan-Nachrichten liefern keine Werte
    assert not any(c == "scan.15" for (c, _m, _f) in values)
    assert ("ctlv3", "scan.15 id", "mf") not in values


def test_definitions_temperature_bounds_allow_negative():
    d = _by_key(model.parse_definitions(SAMPLE))[
        ("ctlv3", "Hc1MinFlowTempDesired", "value")
    ]
    # A1: °C darf negativ sein (kein Klemmen bei 0)
    assert d.min_value == -60
    assert d.max_value == 150
    assert d.step == 0.5
    assert d.unit == "°C"
    assert d.numeric is True


def test_definitions_writable_from_write_message():
    d = _by_key(model.parse_definitions(SAMPLE))[("ctlv3", "Hc1HeatCurve", "value")]
    assert d.writable is True          # aus der -w-Nachricht
    assert d.numeric is True           # EXP ohne values
    assert d.unit is None              # "" -> None


def test_definitions_skip_ign_and_ident_and_multi_label():
    descs = _by_key(model.parse_definitions(SAMPLE))
    # IGN-Feld wird übersprungen
    assert ("ctlv3", "Status01", "ign") not in descs
    # Mehrfeld -> Label "<message> <field>"
    assert descs[("ctlv3", "Status01", "flow")].label == "Status01 flow"
    # Ident/Scan erzeugt keine Entity
    assert not any(m == "scan.15 id" for (_c, m, _f) in descs)


def test_parse_device_meta_maps_scan_to_circuit():
    meta = model.parse_device_meta(SAMPLE)
    assert meta["ctlv3"] == {
        "manufacturer": "Vaillant", "model": "CTLV3", "sw": "1.2", "hw": "3.4",
    }


def test_parse_global_filters_keys():
    g = model.parse_global(SAMPLE)
    assert g == {"messages": 605, "signal": True, "version": "26.1"}
    assert "access" not in g


def test_parse_definitions_survives_global_int_messages():
    # global.messages ist ein int -> darf nicht crashen
    assert model.parse_definitions({"global": {"messages": 605}}) == []


def _fd(values):
    return model.FieldDesc(
        circuit="c", message="m", field="f", label="l", unit=None, values=values,
        numeric=False, min_value=None, max_value=None, step=None, writable=True,
    )


def test_is_binary_and_tokens():
    assert model.is_binary(_fd({"0": "off", "1": "on"})) is True
    assert model.is_binary(_fd({"0": "no", "1": "yes"})) is True
    assert model.is_binary(_fd({"0": "off", "1": "auto", "2": "day"})) is False
    assert model.is_binary(_fd(None)) is False
    assert model.bool_tokens(_fd({"0": "no", "1": "yes"})) == ("yes", "no")


def test_is_error_status():
    err = model.FieldDesc(
        circuit="ctlv3", message="Currenterror", field="error", label="l",
        unit=None, values=None, numeric=True, min_value=None, max_value=None,
        step=None, writable=False,
    )
    assert model.is_error_status(err) is True
    assert model.is_error_status(_fd(None)) is False  # message="m"


def test_value_is_on():
    assert model.value_is_on("on") is True
    assert model.value_is_on("off") is False
    assert model.value_is_on(None) is None


def test_parse_ages_reads_lastup_per_message():
    """`?verbose` liefert `lastup` je Nachricht -- Grundlage der Frische-Erkennung."""
    data = {
        "ctlv3": {
            "messages": {
                "Z1RoomTemp": {
                    "name": "Z1RoomTemp",
                    "lastup": 1700000100,
                    "fields": {"0": {"name": "temp", "value": 22.0}},
                },
                "HwcTempDesired": {
                    "name": "HwcTempDesired",
                    "lastup": 1700000000,
                    "fields": {"0": {"name": "temp", "value": 50}},
                },
            }
        }
    }
    ages = model.parse_ages(data)
    assert ages == {
        ("ctlv3", "Z1RoomTemp"): 1700000100,
        ("ctlv3", "HwcTempDesired"): 1700000000,
    }


def test_parse_ages_skips_messages_without_lastup():
    """Ohne `verbose` fehlt `lastup` -- dann darf nichts gemeldet werden."""
    data = {"c": {"messages": {"M": {"name": "M", "fields": {}}}}}
    assert model.parse_ages(data) == {}


def test_parse_definitions_passive_multifield_readonly():
    """SetMode (passiv, mehrfeldrig) -> Felder read-only + passive-Flag."""
    data = {"wp0": {"messages": {"SetMode": {
        "name": "SetMode", "passive": True, "write": True,
        "fielddefs": [
            {"name": "hcmode", "type": "UCH", "values": {"0": "auto"}},
            {"name": "releasebackup", "type": "UCH", "values": {"0": "off", "1": "on"}},
        ],
    }}}}
    descs = {d.field: d for d in model.parse_definitions(data)}
    assert set(descs) == {"hcmode", "releasebackup"}
    assert all(d.passive and not d.writable for d in descs.values())


def test_parse_definitions_single_field_write_is_writable():
    """Einzelfeld-Write bleibt schreibbar; nicht passiv."""
    data = {"c": {"messages": {
        "Temp": {"name": "Temp", "write": False,
                 "fielddefs": [{"name": "value", "type": "EXP", "unit": "°C"}]},
        "Temp-w": {"name": "Temp", "write": True,
                   "fielddefs": [{"name": "value", "type": "EXP", "unit": "°C"}]},
    }}}
    d = model.parse_definitions(data)[0]
    assert d.writable is True and d.passive is False


def test_parse_values_includes_passive_command():
    """releasebackup aus der passiv mitgehörten SetMode wird sichtbar."""
    data = {"wp0": {"messages": {"SetMode": {
        "name": "SetMode", "passive": True, "write": True,
        "fields": {"releasebackup": {"name": "releasebackup", "value": 1}},
    }}}}
    assert model.parse_values(data)[("wp0", "SetMode", "releasebackup")] == 1


def test_parse_values_skips_pure_write():
    """Reine Write-Nachricht (nicht passiv) liefert keinen Wert."""
    data = {"c": {"messages": {"Cmd": {
        "name": "Cmd", "write": True,
        "fields": {"value": {"name": "value", "value": 5}},
    }}}}
    assert model.parse_values(data) == {}


def _one(data):
    return model.parse_definitions(data)[0]


def test_divisor_folds_into_step_for_integer_types():
    """UIN/SCH mit Divisor 10 -> Schritt 0.1 (COP, aktuelle Leistung)."""
    for btype in ("UIN", "SCH"):
        d = _one({"c": {"messages": {"CopHc": {
            "name": "CopHc",
            "fielddefs": [{"name": "value", "type": btype, "divisor": 10}],
        }}}})
        assert d.step == 0.1, btype


def test_no_divisor_keeps_integer_step():
    """UCH ohne Divisor (eloBlock PartLoad) bleibt Schritt 1 -> 0 Stellen."""
    d = _one({"c": {"messages": {"PartloadHcKW": {
        "name": "PartloadHcKW", "unit": "kW",
        "fielddefs": [{"name": "value", "type": "UCH", "unit": "kW"}],
    }}}})
    assert d.step == 1


def test_factor_negative_divisor_stays_coarse():
    """Faktor (Divisor < 0) verfeinert nicht -> Schritt bleibt 1."""
    d = _one({"c": {"messages": {"HwcStarts": {
        "name": "HwcStarts",
        "fielddefs": [{"name": "value", "type": "UIN", "divisor": -100}],
    }}}})
    assert d.step == 1


def test_parse_decode_errors_collects_broken_messages():
    """Nachrichten mit `decodeerror` werden erkannt, saubere nicht."""
    data = {"ctlv3": {"messages": {
        "Z2Shortname": {"name": "Z2Shortname", "decodeerror": "ERR: invalid position"},
        "HwcTempDesired": {"name": "HwcTempDesired",
                           "fields": {"value": {"name": "value", "value": 50}}},
    }}}
    assert model.parse_decode_errors(data) == {("ctlv3", "Z2Shortname")}


def test_parse_decode_errors_skips_ident_and_empty():
    data = {"scan": {"messages": {"x": {"name": "x", "decodeerror": "e"}}},
            "c": {"messages": {"ok": {"name": "ok", "fields": {}}}}}
    assert model.parse_decode_errors(data) == set()


def _wc_fd(**kw):
    base = dict(circuit="c", message="m", field="value", label="m", unit=None,
               values=None, numeric=False, min_value=None, max_value=None,
               step=None, writable=False)
    base.update(kw)
    return model.FieldDesc(**base)


def test_writable_control_only_for_number_select_switch():
    # schreibbares Text-Feld (Zonen-Kurzbezeichnung) -> keine Schreib-Plattform
    assert model.writable_control(_wc_fd(writable=True)) is False
    # schreibbar numerisch -> number
    assert model.writable_control(_wc_fd(writable=True, numeric=True, step=1)) is True
    # schreibbar mit Werte-Liste -> select/switch
    assert model.writable_control(_wc_fd(writable=True, values={"0": "off"})) is True
    # read-only -> nie Schreib-Control
    assert model.writable_control(_wc_fd(writable=False, numeric=True)) is False


def _msg_fd(message, **kw):
    return _wc_fd(message=message, label=message, **kw)


_NO_SKIP = lambda key: False


def test_stale_ignores_never_read_and_uses_ebusd_clock():
    ages = {("c", "old"): 1000, ("c", "fresh"): 5000, ("c", "never"): 0}
    # Bezug ist der jüngste lastup (5000), nicht die HA-Uhr; lastup 0 nie "stale"
    assert model.stale_keys(ages, 1800, _NO_SKIP) == [("c", "old")]


def test_stale_all_never_read_is_empty():
    assert model.stale_keys({("c", "a"): 0, ("c", "b"): 0}, 1800, _NO_SKIP) == []


def test_stale_oldest_first_and_skip():
    ages = {("c", "a"): 2000, ("c", "b"): 1000, ("c", "p"): 500, ("c", "x"): 9000}
    skip = lambda key: key == ("c", "p")
    assert model.stale_keys(ages, 1800, skip) == [("c", "b"), ("c", "a")]


def test_unread_lastup_zero_and_missing():
    fields = [_msg_fd("zero"), _msg_fd("missing"), _msg_fd("read")]
    ages = {("c", "zero"): 0, ("c", "read"): 4000}
    assert model.unread_keys(fields, ages, _NO_SKIP) == [("c", "zero"), ("c", "missing")]


def test_unread_rw_register_with_lastup_zero_is_read():
    # r;w-Register (z. B. StorageTempDesiredStop) hat einen Lese-Eintrag -> lesen
    fields = [_msg_fd("rw", writable=True)]
    assert model.unread_keys(fields, {("c", "rw"): 0}, _NO_SKIP) == [("c", "rw")]


def test_unread_skips_write_only_and_passive():
    fields = [_msg_fd("wonly", writable=True), _msg_fd("SetMode", passive=True),
              _msg_fd("SetMode", field="hc1", passive=True)]
    ages = {("c", "SetMode"): 0}
    assert model.unread_keys(fields, ages, _NO_SKIP) == []


def test_unread_dedups_multi_field_and_honours_skip():
    fields = [_msg_fd("Status", field="a"), _msg_fd("Status", field="b"), _msg_fd("done")]
    ages = {("c", "Status"): 0, ("c", "done"): 0}
    skip = lambda key: key == ("c", "done")
    assert model.unread_keys(fields, ages, skip) == [("c", "Status")]


def test_passive_keys():
    fields = [_msg_fd("SetMode", passive=True), _msg_fd("Other")]
    assert model.passive_keys(fields) == {("c", "SetMode")}


_HWC_MODES = {"0": "disabled", "1": "on", "2": "off", "3": "auto"}


def test_water_heater_sensocomfort():
    fields = [
        _msg_fd("HwcTempDesired", circuit="ctlv3", numeric=True, writable=True),
        _msg_fd("HwcStorageTemp", circuit="ctlv3", numeric=True),
        _msg_fd("HwcOpMode", circuit="ctlv3", values={"0": "off", "1": "auto"}, writable=True),
    ]
    (spec,) = model.water_heater_specs(fields)
    assert (spec.circuit, spec.target.message, spec.current.message) == (
        "ctlv3", "HwcTempDesired", "HwcStorageTemp")
    assert spec.opmode.message == "HwcOpMode" and spec.target_settable


def test_water_heater_vrc470_names():
    fields = [
        _msg_fd("HwcTempDesired", circuit="470", numeric=True, writable=True),
        _msg_fd("DisplayedHwcStorageTemp", circuit="470", numeric=True),
        _msg_fd("HwcOPMode", circuit="470", values={"0": "off", "2": "auto"}),
    ]
    (spec,) = model.water_heater_specs(fields)
    assert spec.current.message == "DisplayedHwcStorageTemp"
    assert spec.opmode.message == "HwcOPMode" and not spec.opmode.writable


def test_water_heater_needs_writable_controller_setpoint():
    fields = [_msg_fd("HwcTempDesired", circuit="x", numeric=True)]
    assert model.water_heater_specs(fields) == []


def _mode_msg(name, fields, *, write=False, passive=False):
    """ebusd message as in `/data?def&write&verbose`; fields: (name, type, value, values)."""
    msg = {
        "name": name, "write": write, "passive": passive, "zz": 37,
        "fielddefs": [
            {"name": n, "type": t, **({"unit": "°C"} if t == "D2C" else {}),
             **({"values": vals} if vals else {})}
            for n, t, _, vals in fields
        ],
    }
    if not write:
        msg["fields"] = {n: {"name": n, "value": v} for n, _, v, _ in fields}
    return msg


_MC_MODES = {**_HWC_MODES, "4": "eco", "5": "low"}
_MC_TYPES = {"0": "inactive", "1": "mixer", "2": "fixed", "3": "hwc", "6": "circulation"}


def _dhw_circuit(mctype="hwc", cylinder=58.12):
    """Hot water circuit of the Mode/Status family (values: geoTHERM, issue #2)."""
    return {"messages": {
        "Mode": _mode_msg("Mode", [
            ("temp", "UCH", 45, None), ("hwcmode", "UCH", "auto", _HWC_MODES),
            ("hwcmode_1", "UCH", "disabled", _HWC_MODES),
            ("mctype", "UCH", mctype, _MC_TYPES), ("daynight", "UCH", "day", None)]),
        "Status": _mode_msg("Status", [
            ("temp", "UCH", 0, None), ("onoff", "UCH", "off", {"0": "off", "1": "on"}),
            ("temp_1", "D2C", cylinder, None), ("temp_2", "UCH", 45, None)]),
        "SetTempDesired-w": _mode_msg(
            "SetTempDesired", [("value", "UCH", None, None)], write=True),
        "SetMode-w": _mode_msg("SetMode", [("value", "UCH", None, _HWC_MODES)], write=True),
    }}


def _mixer_circuit(mctype="mixer"):
    return {"messages": {
        "Mode": _mode_msg("Mode", [
            ("tempdesired", "UCH", 23, None), ("mcmode", "UCH", "on", _MC_MODES),
            ("mctype", "UCH", mctype, _MC_TYPES), ("daynight", "UCH", "day", None)]),
        "Status": _mode_msg("Status", [
            ("flowtempdesired", "UCH", 31, None), ("flowtemp", "D2C", 28.62, None),
            ("tempdesired", "UCH", 23, None)]),
        "SetTempDesired-w": _mode_msg(
            "SetTempDesired", [("value", "UCH", None, None)], write=True),
        "SetMode-w": _mode_msg("SetMode", [("value", "UCH", None, _MC_MODES)], write=True),
    }}


def _specs(data, build):
    return build(model.parse_definitions(data)), model.parse_values(data)


def test_water_heater_mode_family_reads_status_and_writes_set_messages():
    (spec,), values = _specs({"hwc": _dhw_circuit()}, model.water_heater_specs)
    assert (spec.target.message, spec.target.field) == ("Mode", "temp")
    assert (spec.current.message, spec.current.field) == ("Status", "temp_1")
    assert (spec.opmode.message, spec.opmode.field) == ("Mode", "hwcmode")
    assert spec.target_settable and spec.target_write.message == "SetTempDesired"
    assert spec.opmode_write.message == "SetMode" and spec.opmode_write.writable
    assert (spec.step, spec.hidden) == (1, ("disabled",))
    assert values[spec.current.key] == 58.12 and values[spec.target.key] == 45
    assert values[spec.opmode.key] == "auto"
    assert model.spec_active(spec, values) is True


def test_water_heater_mode_family_not_for_circulation():
    data = {"cc": _dhw_circuit(mctype="circulation", cylinder=None)}
    (spec,), values = _specs(data, model.water_heater_specs)
    assert model.spec_active(spec, values) is False


def test_spec_active_unknown_until_kind_arrives():
    (spec,), _ = _specs({"hwc": _dhw_circuit()}, model.water_heater_specs)
    assert model.spec_active(spec, {}) is None
    assert model.spec_active(spec, {spec.kind.key: None}) is None


def test_spec_active_without_kind_is_always_active():
    fields = [
        _msg_fd("HwcTempDesired", circuit="ctlv3", numeric=True, writable=True),
    ]
    (spec,) = model.water_heater_specs(fields)
    assert spec.kind is None and model.spec_active(spec, {}) is True


def test_water_heater_mode_family_without_write_messages_is_display_only():
    data = {"hwc": _dhw_circuit()}
    for key in ("SetTempDesired-w", "SetMode-w"):
        del data["hwc"]["messages"][key]
    (spec,), _ = _specs(data, model.water_heater_specs)
    assert not spec.target_settable
    assert spec.target_write is None and spec.opmode_write is None


def test_water_heater_mode_family_ignores_multi_field_or_passive_set_mode():
    data = {"hwc": _dhw_circuit()}
    msgs = data["hwc"]["messages"]
    msgs["SetMode-w"] = _mode_msg("SetMode", [
        ("a", "UCH", None, _HWC_MODES), ("b", "UCH", None, None)], write=True)
    (spec,), _ = _specs(data, model.water_heater_specs)
    assert spec.opmode_write is None
    msgs["SetMode-w"] = _mode_msg(
        "SetMode", [("value", "UCH", None, _HWC_MODES)], write=True, passive=True)
    (spec,), _ = _specs(data, model.water_heater_specs)
    assert spec.opmode_write is None


def test_water_heater_mode_family_needs_unique_field_names():
    # older definitions repeat "temp"; the cylinder sensor cannot be identified
    data = {"hwc": _dhw_circuit()}
    data["hwc"]["messages"]["Status"] = _mode_msg("Status", [
        ("temp", "UCH", 0, None), ("onoff", "UCH", "off", None),
        ("temp", "D2C", 58.12, None), ("temp", "UCH", 45, None)])
    assert _specs(data, model.water_heater_specs)[0] == []


def test_water_heater_controller_set_wins_over_mode_family():
    data = {"x": _dhw_circuit()}
    data["x"]["messages"]["HwcTempDesired"] = _mode_msg(
        "HwcTempDesired", [("value", "UCH", 50, None)])
    data["x"]["messages"]["HwcTempDesired-w"] = _mode_msg(
        "HwcTempDesired", [("value", "UCH", None, None)], write=True)
    (spec,), _ = _specs(data, model.water_heater_specs)
    assert spec.target.message == "HwcTempDesired" and spec.kind is None


def test_no_water_heater_for_mixer_circuit_and_no_thermostat_for_dhw():
    data = {"hwc": _dhw_circuit(), "mc": _mixer_circuit()}
    assert [s.circuit for s in _specs(data, model.water_heater_specs)[0]] == ["hwc"]
    assert [s.circuit for s in _specs(data, model.climate_specs)[0]] == ["mc"]


def test_climate_mode_family_mixer_circuit():
    (spec,), values = _specs({"mc": _mixer_circuit()}, model.climate_specs)
    assert (spec.target.message, spec.target.field) == ("Mode", "tempdesired")
    assert spec.target_write.message == "SetTempDesired"
    assert (spec.opmode.field, spec.opmode_write.message) == ("mcmode", "SetMode")
    assert (spec.off, spec.auto, spec.heat) == ("off", "auto", "on")
    assert spec.current is None and spec.setpoint is None
    assert (spec.step, spec.hidden, spec.label) == (1, ("disabled",), "Heizkreis")
    assert values[spec.target.key] == 23 and values[spec.opmode.key] == "on"
    assert model.spec_active(spec, values) is True


def test_climate_mode_family_fixed_value_circuit_is_inactive():
    (spec,), values = _specs({"mc": _mixer_circuit(mctype="fixed")}, model.climate_specs)
    assert model.spec_active(spec, values) is False


def test_climate_mode_family_needs_writable_setpoint():
    data = {"mc": _mixer_circuit()}
    del data["mc"]["messages"]["SetTempDesired-w"]
    assert _specs(data, model.climate_specs)[0] == []


def test_climate_mode_family_without_set_mode_has_no_mode_roles():
    data = {"mc": _mixer_circuit()}
    del data["mc"]["messages"]["SetMode-w"]
    (spec,), _ = _specs(data, model.climate_specs)
    assert spec.opmode_write is None
    assert (spec.off, spec.auto, spec.heat) == (None, None, None)


def test_climate_zone_registers_win_over_mode_family():
    data = {"x": _mixer_circuit()}
    values = {"0": "off", "1": "auto", "2": "day"}
    for name, vals in (("Z1DayTemp", None), ("Z1OpMode", values)):
        data["x"]["messages"][name] = _mode_msg(name, [("value", "UCH", 20, vals)])
        data["x"]["messages"][name + "-w"] = _mode_msg(
            name, [("value", "UCH", None, vals)], write=True)
    (spec,), _ = _specs(data, model.climate_specs)
    assert spec.target.message == "Z1DayTemp" and spec.kind is None


def _zone_fields(circuit, target, opmode, values, *, extra=()):
    return [
        _msg_fd(target, circuit=circuit, numeric=True, writable=True),
        _msg_fd(opmode, circuit=circuit, values=values, writable=True),
        *extra,
    ]


def test_climate_sensocomfort_zones_by_label():
    values = {"0": "off", "1": "auto", "2": "day", "3": "night"}
    fields = _zone_fields("ctlv3", "Z1DayTemp", "Z1OpMode", values,
                          extra=[_msg_fd("Z1RoomTemp", circuit="ctlv3", numeric=True)])
    (spec,) = model.climate_specs(fields)
    assert (spec.circuit, spec.zone, spec.target.message, spec.current.message) == (
        "ctlv3", 1, "Z1DayTemp", "Z1RoomTemp")
    assert (spec.off, spec.auto, spec.heat) == ("off", "auto", "day")
    assert spec.setpoint is None and not spec.target_manual_only


def test_climate_vrc470_heating_circuit():
    values = {"2": "auto", "3": "on", "4": "night", "5": "summer"}
    fields = _zone_fields("470", "Hc1DayTemp", "Hc1OPMode", values, extra=[
        _msg_fd("DisplayedRoomTemp", circuit="470", numeric=True),
        _msg_fd("DisplayedHc1RoomTempDesired", circuit="470", numeric=True),
        _msg_fd("Hc2OPMode", circuit="470", values=values),  # zweiter Kreis ohne Sollwert
    ])
    (spec,) = model.climate_specs(fields)
    assert (spec.zone, spec.current.message, spec.setpoint.message) == (
        1, "DisplayedRoomTemp", "DisplayedHc1RoomTempDesired")
    assert (spec.off, spec.auto, spec.heat) == ("summer", "auto", "on")
    assert not spec.target_manual_only


def test_climate_vrc430_setpoint_is_manual_only():
    values = {"0": "off", "1": "manual", "2": "auto"}
    fields = _zone_fields("430", "Hc1ManualOPRoomTempDesired", "Hc1OPMode", values)
    (spec,) = model.climate_specs(fields)
    assert (spec.off, spec.auto, spec.heat) == ("off", "auto", "manual")
    assert spec.target_manual_only and spec.current is None


def test_climate_hc_setpoint_without_mode_is_no_zone():
    # Mischermodul: Hc2ManualOPRoomTempDesired ohne Betriebsart
    fields = [_msg_fd("Hc2ManualOPRoomTempDesired", circuit="mc", numeric=True, writable=True)]
    assert model.climate_specs(fields) == []


def test_climate_needs_writable_setpoint():
    fields = [_msg_fd("Z1DayTemp", circuit="ctlv3", numeric=True)]
    assert model.climate_specs(fields) == []
