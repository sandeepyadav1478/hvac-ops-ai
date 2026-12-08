"""Part B: morning triage. Everything in this file is plain code: loading, grouping, evidence and
the AED arithmetic. The AI (writer.py) only writes words on top of these facts.

Money model, per flagged meter and night:
  metered  = tonight's cooling_kwh minus the previous reading (what billing would charge)
  expected = water volume x the meter's own kWh-per-m3 from nights before the flag
             (tariff typical 2.326 if there is no plausible history); if the volume is not
             usable (stale or reset), the unit's typical kWh per night
  gap      = metered - expected; ignored when within max(3 kWh, 20%) as normal variation
  A negative metered value means the register went backwards: the bill must be held, so the
  night's expected use is at risk, and billing the raw value would issue a wrong credit.
  "So far" adds the nights in the unbroken run ending tonight, extrapolated by the rule's
  nights-in-a-row count when the run fills the whole 14-night window.
Rules that do not change the bill (F2, T3) are not priced; their plant-energy cost is not estimated.
"""
import csv
import datetime as dt
import json
import pathlib
import statistics
from collections import Counter, defaultdict

RULES = {
    "R3": dict(rank=1, owner="developer", bill="measure", plain="Running total is negative",
               cause="Software or decoding error",
               checks=["Check how the running-total field is decoded for these meters (sign and scaling)",
                       "Re-read the meter and compare with its display"]),
    "R2": dict(rank=2, owner="site_team", bill="measure", plain="Running total reset to zero",
               cause="Meter replaced or memory reset",
               checks=["Confirm whether the meter was replaced or reset",
                       "Record the old meter's final reading and the new meter's start reading",
                       "Update the meter register so billing restarts from the right value"]),
    "R1": dict(rank=3, owner="developer", bill="measure", plain="Running total went down",
               cause="Meter replaced, or the wrong register is being read",
               checks=["Compare the received value with the meter's display",
                       "Check whether the wrong register or an old stored value is being read",
                       "Hold the bill until the running total is confirmed"]),
    "U2": dict(rank=4, owner="developer", bill="measure", plain="All six values identical to the last readings",
               cause="Software resending stored values, or meters that stopped updating",
               checks=["Check the gateway is polling the meters and not resending cached values",
                       "Check the gateway's last successful read time and error log",
                       "If the gateway is healthy, ask the site team to check the meter displays"]),
    "E1": dict(rank=5, owner="site_team", bill="measure", plain="0 kWh although water passed",
               cause="Temperature sensors missing, swapped or broken, or a calculator fault",
               checks=["Check both temperature sensors are fitted, connected and in their pockets",
                       "Check the energy calculator is configured and counting",
                       "For new meters, confirm commissioning was completed and signed off"]),
    "E2": dict(rank=6, owner="site_team", bill="measure", plain="kWh stopped counting while water flowed",
               cause="Sensor or calculator fault that started recently",
               checks=["Check the temperature sensors and the energy calculator",
                       "Compare the meter display with the data received"]),
    "T1": dict(rank=7, owner="site_team", bill="measure", plain="Temperature outside 4 to 40 C (120 C means unplugged)",
               cause="Failed or disconnected temperature sensor",
               checks=["Check the temperature sensor and its cable (120 C means unplugged)",
                       "Reconnect or replace the sensor"]),
    "T2": dict(rank=8, owner="site_team", bill="measure", plain="Return colder than supply while water flows",
               cause="Supply and return sensors swapped, or meter set to heating mode",
               checks=["Check whether the supply and return sensors are swapped",
                       "Check the meter is not set to heating mode"]),
    "F1": dict(rank=9, owner="site_team", bill="measure", plain="Water flowing backwards",
               cause="Flow sensor fitted the wrong way round",
               checks=["Check the flow sensor's direction arrow against the pipe flow",
                       "Check for backflow when the control valve is closed"]),
    "E4": dict(rank=10, owner="site_team", bill="measure", plain="Very high kWh for the water used",
               cause="Return sensor reading too warm, or a wrong meter setting",
               checks=["Check the return temperature sensor", "Check the meter configuration (units, pulse value)",
                       "Do not bill on these readings until checked"]),
    "E3": dict(rank=11, owner="site_team", bill="measure", plain="Very low kWh for the water used",
               cause="Sensors in the wrong place, or a bypass",
               checks=["Check the supply and return sensors are in the right pipes and pockets",
                       "Check for a bypass that sends water past the coil"]),
    "E5": dict(rank=12, owner="site_team", bill="measure", plain="Meter power does not match flow x temperature difference",
               cause="Wrong meter configuration", checks=["Check the meter's flow and temperature configuration"]),
    "T3": dict(rank=13, owner="site_team", bill="none", plain="Supply water too warm (above 15 C)",
               cause="One meter: a sensor. Most of a building: a plant problem",
               checks=["Check the chilled-water supply temperature at the plant and the building riser",
                       "If only these units are warm, check their supply sensors"]),
    "U1": dict(rank=14, owner="developer", bill="measure", plain="Use 4x or more the usual night",
               cause="Real heavy use, a catch-up after missed nights, or a meter error",
               checks=["Check the dashboard for missed reads on the previous nights",
                       "If no nights were missed, confirm the use with the resident before billing"]),
    "F2": dict(rank=15, owner="site_team", bill="none", plain="Water flowing with no temperature difference",
               cause="Valve stuck open or actuator failed",
               checks=["Check the control valve and actuator: water flows with no temperature difference, so the valve is not closing"]),
}
NEED = {
    "reading_flag.csv": {"flag_id", "night", "building_id", "building_name", "unit", "floor", "meter_id", "rule",
                         "severity", "message", "nights_in_a_row", "first_flagged_night"},
    "readings_last14.csv": {"meter_id", "night", "cooling_kwh", "volume_m3"},
    "meters.csv": {"meter_id", "building_id", "unit", "floor", "unit_type", "gateway_id", "installed", "typical_kwh_per_night"},
    "buildings.csv": {"building_id", "building_name", "meters_checked"},
    "building_callouts.csv": {"building_id", "rule", "line"},
}
SEV = {"High": 3, "Medium": 2, "Low": 1}
MONEY_NOTE = {
    "U2": "Probably recoverable: if the meters are still counting, the next good reading catches up.",
    "held": "The bill must be held until the running total is confirmed; nothing is lost if fixed before billing.",
    "under": "Lost unless billed on an estimate: the meter is not recording this energy.",
    "over": "Customers would be over-charged: a dispute and credit risk, not extra revenue.",
    "mixed": "Mixed: some meters under-record and some over-record; see each meter.",
    "no_error_visible": "Tonight's kWh matches the water that flowed, so the bill looks right; the fault still needs fixing.",
    "no_bill_effect": "Does not change the bill; it affects comfort or plant efficiency (not priced).",
}
day = dt.date.fromisoformat


def load(data_dir: str | pathlib.Path) -> dict:
    d = pathlib.Path(data_dir)
    tables = {}
    for name, cols in NEED.items():
        with (d / name).open(encoding="utf-8", newline="") as f:
            r = csv.DictReader(f)
            if missing := cols - set(r.fieldnames or []):
                raise ValueError(f"{name} is missing columns: {sorted(missing)}")
            tables[name] = list(r)
    flags = tables["reading_flag.csv"]
    if unknown := {f["rule"] for f in flags} - RULES.keys():
        raise ValueError(f"reading_flag.csv has rules this tool does not know: {sorted(unknown)}")
    for f in flags:
        f["nights_in_a_row"], f["floor"] = int(f["nights_in_a_row"]), int(f["floor"])
    meters = {m["meter_id"]: {**m, "floor": int(m["floor"]), "typical_kwh_per_night": float(m["typical_kwh_per_night"])}
              for m in tables["meters.csv"]}
    hist = defaultdict(list)
    for r in tables["readings_last14.csv"]:
        hist[r["meter_id"]].append({"night": r["night"], "kwh": float(r["cooling_kwh"]), "m3": float(r["volume_m3"])})
    for h in hist.values():
        h.sort(key=lambda r: r["night"])
    tariff = json.loads(next(d.glob("tariff*.json")).read_text(encoding="utf-8"))
    return {"flags": flags, "meters": meters, "hist": hist, "tariff": tariff,
            "buildings": {b["building_id"]: b for b in tables["buildings.csv"]},
            "callouts": tables["building_callouts.csv"], "night": max(f["night"] for f in flags)}


def meter_money(meter: dict, flags: list[dict], hist: list[dict], tariff: dict) -> dict:
    """kWh this meter's flags put at risk tonight and so far, by direction. See module docstring."""
    rules = {f["rule"] for f in flags}
    first = min(f["first_flagged_night"] for f in flags)
    streak = max(f["nights_in_a_row"] for f in flags)
    out = {"direction": "no_bill_effect", "per_night_kwh": 0.0, "so_far_kwh": 0.0, "nights_counted": 0,
           "extrapolated": False, "wrong_credit_kwh": 0.0, "ratio": None, "ratio_source": None, "method": None,
           "missed_nights_before_tonight": 0, "tonight_kwh": None, "tonight_m3": None}
    if all(RULES[r]["bill"] == "none" for r in rules):
        return out
    nights = [{"night": b["night"], "gap": (day(b["night"]) - day(a["night"])).days,
               "dk": b["kwh"] - a["kwh"], "dv": b["m3"] - a["m3"]} for a, b in zip(hist, hist[1:])]
    if not nights:
        out.update(direction="cannot_tell", method="no reading history")
        return out
    healthy = [n["dk"] / n["dv"] for n in nights if n["night"] < first and n["dk"] > 0 and n["dv"] > 0]
    med = statistics.median(healthy) if len(healthy) >= 3 else None
    if med and 0.8 <= med <= 5:  # plausible: roughly 0.7 to 4.3 C temperature difference
        ratio, src = med, "own history"
    else:
        ratio, src = tariff["typical_kwh_per_m3"], "tariff typical"

    def assess(n):
        if n["dv"] > 0:
            exp, how = n["dv"] * ratio, f"volume x {src} kWh/m3"
        else:
            exp, how = meter["typical_kwh_per_night"] * n["gap"], "typical kWh per night"
        if n["dk"] < 0:
            return exp, "held", how
        gap = n["dk"] - exp
        if abs(gap) <= max(3.0, 0.2 * exp):
            return 0.0, None, how
        return abs(gap), ("over" if gap > 0 else "under"), how

    last = nights[-1]
    amt, direction, how = assess(last)
    out.update(ratio=round(ratio, 3), ratio_source=src, method=how, missed_nights_before_tonight=last["gap"] - 1,
               tonight_kwh=round(last["dk"], 2), tonight_m3=round(last["dv"], 2),
               wrong_credit_kwh=-last["dk"] if last["dk"] < 0 else 0.0)
    if not direction:
        out["direction"] = "no_error_visible"
        return out
    side = lambda d: "under" if d == "held" else d
    total, count = 0.0, 0
    for n in reversed(nights):
        a, d, _ = assess(n)
        if not d or side(d) != side(direction):
            break
        total, count = total + a, count + n["gap"]
    if count >= sum(n["gap"] for n in nights) and streak > count:
        total, count, out["extrapolated"] = total / count * streak, streak, True
    out.update(direction=direction, per_night_kwh=amt / last["gap"], so_far_kwh=total, nights_counted=count)
    return out


def _evidence(gid: str, g: dict, data: dict, rule_buildings: dict) -> list[dict]:
    ms, n, rule = g["meters"], len(g["meters"]), g["rule"]
    b = data["buildings"].get(g["building_id"], {})
    ev = []
    if g["callout"]:
        ev.append(f"Existing dashboard call-out: {g['callout']}")
    if n >= 2 and b.get("meters_checked"):
        ev.append(f"{n} of {b['meters_checked']} meters in {g['building_name']} are in this group")
    gw = Counter(m["gateway_id"] for m in ms)
    top, k = gw.most_common(1)[0]
    if n >= 3 and k / n >= 0.6:
        ev.append(f"{k} of {n} meters report through gateway {top}")
    elif n >= 2:
        ev.append(f"The meters use {len(gw)} different gateways")
    floors = sorted({m["floor"] for m in ms})
    if n >= 2:
        adjacent = len(floors) > 1 and floors == list(range(floors[0], floors[-1] + 1))
        ev.append(f"Floors {floors[0]} to {floors[-1]}" + (" (adjacent floors)" if adjacent else ""))
    starts = sorted(m["first_flagged_night"] for m in ms)
    if n >= 2:
        spread = (day(starts[-1]) - day(starts[0])).days
        ev.append(f"All first flagged within one night of {starts[0]}" if spread <= 1
                  else f"First flagged on different nights, from {starts[0]} to {starts[-1]}")
    installs = sorted(m["installed"] for m in ms)
    if n >= 2 and (day(installs[-1]) - day(installs[0])).days <= 14:
        ev.append(f"All installed between {installs[0]} and {installs[-1]}")
    recent = [m for m in ms if 0 <= (day(m["first_flagged_night"]) - day(m["installed"])).days <= 30]
    if recent:
        ev.append(f"{len(recent)} of {n} meters were first flagged within 30 days of being installed")
    co = Counter(r for m in ms for r in m["rules"] if r != rule)
    if co:
        ev.append("The same meters also broke: " + ", ".join(f"{r} ({RULES[r]['plain']}, {c} meters)" for r, c in co.most_common()))
    drops = {round(m["money"]["wrong_credit_kwh"], 1) for m in ms if m["money"]["wrong_credit_kwh"]}
    if n >= 2 and len(drops) == 1 and rule in ("R1", "R3"):
        ev.append(f"Every running total dropped by exactly {drops.pop()} kWh")
    missed = [m for m in ms if m["money"]["missed_nights_before_tonight"] > 0]
    if missed:
        ev.append(f"{len(missed)} of {n} meters were not read on the previous night(s), so tonight's reading covers several nights")
    fine = [m for m in ms if m["money"]["direction"] == "no_error_visible"]
    if fine:
        ev.append(f"For {len(fine)} of {n} meters, tonight's kWh matches the water that flowed, so the bill itself looks right")
    if len(rule_buildings[rule]) >= 3:
        ev.append(f"This rule is flagged tonight in {len(rule_buildings[rule])} buildings")
    for m in ms if n <= 3 else []:  # small groups: the readings themselves are the evidence
        x = m["money"]
        line = f"{m['meter_id']} ({m['unit_type']}, installed {m['installed']}): {m['message'].rstrip('.')}."
        if x["tonight_m3"] is not None:
            line += f" Tonight {x['tonight_kwh']} kWh for {x['tonight_m3']} m3 of water"
            line += f"; normal for this meter is {x['ratio']} kWh/m3 ({x['ratio_source']})." if x["ratio"] else "."
        ev.append(line)
    return [{"id": f"{gid}-e{i}", "text": t} for i, t in enumerate(ev, 1)]


def triage(data: dict) -> dict:
    rate = data["tariff"]["cooling_tariff_per_kwh"]
    by_meter = defaultdict(list)
    for f in data["flags"]:
        by_meter[f["meter_id"]].append(f)
    callouts = {(c["building_id"], c["rule"]): c["line"] for c in data["callouts"]}
    raw = defaultdict(list)
    for mid, fl in by_meter.items():
        rules = sorted({f["rule"] for f in fl}, key=lambda r: RULES[r]["rank"])
        primary = rules[0]  # a meter breaking several rules is grouped once, by its most telling rule
        meter = data["meters"].get(mid) or {"gateway_id": "?", "installed": fl[0]["first_flagged_night"],
                                            "unit_type": "?", "typical_kwh_per_night": 0.0}
        pf = next(f for f in fl if f["rule"] == primary)
        raw[(fl[0]["building_id"], primary)].append({
            "meter_id": mid, "unit": fl[0]["unit"], "floor": fl[0]["floor"], "gateway_id": meter["gateway_id"],
            "unit_type": meter["unit_type"], "installed": meter["installed"],
            "typical_kwh_per_night": meter["typical_kwh_per_night"], "rules": rules,
            "severity": max((f["severity"] for f in fl), key=lambda s: SEV.get(s, 0)),
            "nights_in_a_row": pf["nights_in_a_row"], "first_flagged_night": pf["first_flagged_night"],
            "message": pf["message"],
            "money": meter_money(meter, fl, data["hist"].get(mid, []), data["tariff"]),
        })
    rule_buildings = defaultdict(set)
    for (b, r) in raw:
        rule_buildings[r].add(b)
    groups = []
    for (b, rule), ms in raw.items():
        ms.sort(key=lambda m: (m["floor"], m["meter_id"]))
        callout = callouts.get((b, rule))
        owner = "plant_operator" if rule == "T3" and callout else RULES[rule]["owner"]
        mm = [m["money"] for m in ms]
        kinds = {x["direction"] for x in mm if x["direction"] in ("under", "over", "held")}
        direction = (next(iter(kinds)) if len(kinds) == 1 else "mixed") if kinds else (
            "no_bill_effect" if RULES[rule]["bill"] == "none" else "no_error_visible")
        aed = lambda key, ds=("under", "over", "held"): round(sum(x[key] for x in mm if x["direction"] in ds) * rate, 2)
        conf = "high"
        for x in mm:
            if x["direction"] in ("under", "over", "held"):
                c = "low" if x["extrapolated"] or x["method"] == "typical kWh per night" else (
                    "high" if x["ratio_source"] == "own history" else "medium")
                conf = min(conf, c, key=["low", "medium", "high"].index)
        g = {"building_id": b, "building_name": data["buildings"].get(b, {}).get("building_name", b),
             "rule": rule, "rule_plain": RULES[rule]["plain"], "usual_cause": RULES[rule]["cause"],
             "severity": max((m["severity"] for m in ms), key=lambda s: SEV.get(s, 0)),
             "callout": callout, "owner_suggested": owner, "meters": ms,
             "money": {"direction": direction, "per_night_aed": aed("per_night_kwh"), "so_far_aed": aed("so_far_kwh"),
                       "under_so_far_aed": aed("so_far_kwh", ("under",)), "over_so_far_aed": aed("so_far_kwh", ("over",)),
                       "held_so_far_aed": aed("so_far_kwh", ("held",)),
                       "wrong_credit_if_billed_raw_aed": round(sum(x["wrong_credit_kwh"] for x in mm) * rate, 2),
                       "extrapolated": any(x["extrapolated"] for x in mm),
                       "note": MONEY_NOTE["U2" if rule == "U2" and kinds else direction],
                       "confidence": conf if kinds else None}}
        groups.append(g)
    groups.sort(key=lambda g: (-g["money"]["so_far_aed"], -g["money"]["per_night_aed"], -SEV.get(g["severity"], 0), -len(g["meters"])))
    for i, g in enumerate(groups, 1):
        g["group_id"] = f"G{i:02d}"
        g["evidence"] = _evidence(g["group_id"], g, data, rule_buildings)
    priced = [g for g in groups if g["money"]["so_far_aed"] > 0]
    return {"night": data["night"], "flags": len(data["flags"]), "meters": len(by_meter), "groups": groups,
            "tariff_aed_per_kwh": rate, "typical_kwh_per_m3": data["tariff"]["typical_kwh_per_m3"],
            "totals": {"per_night_aed": round(sum(g["money"]["per_night_aed"] for g in priced), 2),
                       "so_far_aed": round(sum(g["money"]["so_far_aed"] for g in priced), 2),
                       "under_so_far_aed": round(sum(g["money"]["under_so_far_aed"] for g in priced), 2),
                       "over_so_far_aed": round(sum(g["money"]["over_so_far_aed"] for g in priced), 2),
                       "held_so_far_aed": round(sum(g["money"]["held_so_far_aed"] for g in priced), 2)}}
