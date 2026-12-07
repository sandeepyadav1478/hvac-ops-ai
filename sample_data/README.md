# Sample data (all SYNTHETIC)

Every name, phone number, serial number, meter, building and figure in this folder is invented for the test. Any resemblance to real businesses or people is accidental. The tariff is an **example** and is not a CHS tariff.

## partA/ (WhatsApp service-ticket assistant)
| File | What it is |
|---|---|
| `customers.json` | 7 customers, their authorised contacts (phone numbers), sites and contract ids |
| `machines.json` | 15 machines: serial, model, type, site, location, warranty and contract |
| `open_tickets.json` | 2 tickets that are already open |
| `ticket_schema.json` | The JSON your ticket must follow (English, for technicians) |
| `service_policy.md` | The rules the assistant must follow (what it may and must not say, urgency, safety, verification) |
| `scenarios_visible.json` | 7 example conversations (sender phone + messages) |
| `audio/` | Voice notes (Ogg/Opus, like WhatsApp): Hindi, Arabic, and one unclear recording |
| `images/` | Two photos: a machine nameplate and a controller alarm screen (synthetic images) |

## partB/ (morning triage on the billing sense-check)
| File | What it is |
|---|---|
| `reading_flag.csv` | One night of flags (night of 2026-11-26): one row per meter per rule broken, with the message, severity, nights in a row, and that night's six meter values |
| `readings_last14.csv` | The last 14 nights of readings for every flagged meter (a night is missing if the meter was not read) |
| `meters.csv` | Per flagged meter: unit, floor, communications gateway, install date, typical kWh per night |
| `buildings.csv` | Per building: meters checked, clean, problem meters by severity |
| `building_callouts.csv` | The existing dashboard's "more than 10% of a building broke the same rule" lines |
| `tariff_EXAMPLE.json` | Example tariff (AED per kWh) and constants. Example only |

Column notes for `reading_flag.csv`: `nights_in_a_row` counts nights the same meter has broken the same rule; `first_flagged_night` is the first of those nights; `floor` 0 means a ground-floor or podium unit.
