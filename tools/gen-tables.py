#!/usr/bin/env python3
"""Build ACS tables for compiler checks without loading engine or game resources.

The actor compiler normally reads attack states and inherited properties from
the engine. This standalone target uses neutral placeholders for those fields.
Only use its output for static checks and compiling the scripting interface.
"""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path


ABILITIES = {
    "burrow_charge": {"name": "Burrow Charge", "cost": 50, "cooldown": 30, "range": 640, "research": 150,
                      "phase": "rush",
                      "detail": "Burrow Charge: tunnels to its target, erupts for 40 damage and stuns enemies within 144 for 2.5 s"},
    "blink": {"name": "Blink", "cost": 50, "cooldown": 40, "range": 0, "research": 150,
              "phase": "fight", "hp_pct": 50},
    "stalker_blink": {"name": "Blink", "cost": 0, "cooldown": 40, "range": 0, "research": 75,
                      "phase": "fight", "hp_pct": 50, "chase": False},
    "lunge": {"name": "Lunge", "cost": 30, "cooldown": 25, "range": 640, "research": 100,
              "phase": "rush"},
    "jump_jets": {"name": "Jump Jets", "cost": 10, "cooldown": 4, "range": 768, "research": 100,
                  "phase": "rush"},
    "siege_mortar": {"name": "Siege Mortar", "cost": 5, "cooldown": 12, "range": 1600, "research": 125,
                     "phase": "rush", "state": "SiegeLob"},
    "overcharge": {"name": "Overcharge", "cost": 10, "cooldown": 15, "range": 1024, "research": 100,
                   "phase": "rush", "state": "Overcharge"},
    "battle_cry": {"name": "Battle Cry", "cost": 5, "cooldown": 6, "range": 1024, "research": 150,
                   "phase": "rush", "state": "BattleCry"},
    "stimpack": {"name": "Stimpack", "cost": 5, "cooldown": 6, "range": 1024, "research": 100,
                 "phase": "rush", "state": "Stim"},
    "missile_barrage": {"name": "Missile Barrage", "upgrade": "Shoulder Missiles", "cost": 5, "cooldown": 6,
                        "range": 1024, "research": 200, "phase": "rush", "state": "Barrage",
                        "detail": "Missile Barrage: 3 s of homing Devastator rockets from the shoulders, every 15 s"},
    "mind_blast": {"name": "Mind Blast", "cost": 50, "cooldown": 3, "range": 1152, "research": 100,
                   "phase": "rush", "state": "MindBlast",
                   "detail": "Mind Blast: a 150-damage bolt for 50 mana. Out of mana, it sacrifices a Golem Ghost nearby to refill, every 30 s"},
    "phase_blink": {"name": "Phase Blink", "cost": 5, "cooldown": 8, "range": 1152, "research": 100,
                    "phase": "rush", "state": "PhaseBlink",
                    "detail": "Phase Blink: blinks onto its target, and its next strike within 8 s does double damage"},
}

ARMORED_ATTRS = ("Armored", "Massive")

CAT_MELEE, CAT_RANGED, CAT_AIR = 0, 1, 2

FRENZY_PCT = 67

def res_token(ability: str) -> str:
    """Research token class name for an ability (the unit can cast it only while holding one)."""
    return "RS_Res_" + "".join(p.capitalize() for p in ability.split("_"))

def unit_cat(u: dict, has_missile: bool) -> int:
    """Upgrade category of a unit: air, else ranged if it has a Missile state, else melee."""
    if u.get("air"):
        return CAT_AIR
    return CAT_RANGED if has_missile else CAT_MELEE

TYPE_BITS = {"Biological": 1, "Mechanical": 2, "Psionic": 4, "Heroic": 8, "Cloaked": 16, "Detector": 32}

def unit_type_bits(types: dict[str, list[str]], units: dict[str, dict]) -> dict[str, int]:
    """RS_UT_TYPES per unit: Biological unless in `not_biological`, plus the listed types.

    Raises:
        SystemExit: an unknown list name or unit key in [types].
    """
    lists = {"not_biological": None, "mechanical": "Mechanical", "psionic": "Psionic", "heroic": "Heroic"}
    for name, keys in types.items():
        if name not in lists:
            raise SystemExit(f"gen-tables: [types] {name!r} is not one of {', '.join(lists)}")
        unknown = [k for k in keys if k not in units]
        if unknown:
            raise SystemExit(f"gen-tables: [types] {name} names unknown units: {', '.join(unknown)}")
    bits = {}
    for k in units:
        b = 0 if k in types.get("not_biological", []) else TYPE_BITS["Biological"]
        for name, label in lists.items():
            if label and k in types.get(name, []):
                b |= TYPE_BITS[label]
        if units[k].get("hero"):
            b |= TYPE_BITS["Heroic"]   # units.toml hero = true: no [types] entry needed
        if units[k].get("cloak"):
            b |= TYPE_BITS["Cloaked"]
        if units[k].get("detector"):
            b |= TYPE_BITS["Detector"]
        bits[k] = b
    return bits

def up_token(key: str) -> str:
    """Inventory token a player gives a unit when they buy upgrade `key`."""
    return "RS_Upg_" + "".join(p.capitalize() for p in key.split("_"))

UPGRADE_KINDS = ("attack_speed", "regen", "speed", "token", "lifesteal", "armor", "dot")
# variant: every unit of the type spawns as `into` once bought (Research page, flat fee).
# morph: one placed unit at a time becomes `into` on the FORM board (rs_economy.acs RS_Morph);
# its price is generated (morph_cost), never typed, so it always closes the gap between the two
# units' prices.
INTO_KINDS = ("variant", "morph")

def morph_cost(units: dict[str, dict], spec: dict) -> int:
    """A morph's price: the new unit's cost minus the old one's.

    Raises:
        SystemExit: The new unit is cheaper than the old one.
    """
    cost = int(units[spec["into"]]["cost"]) - int(units[spec["unit"]]["cost"])
    if cost < 0:
        raise SystemExit(f"gen-tables: morph {spec['unit']} -> {spec['into']} would cost {cost}: into must cost at least as much")
    return cost

def upgrade_units(spec: dict) -> list[str]:
    """Unit keys an upgrade covers: its `unit` plus any `also` (one purchase, several unit types)."""
    return [spec["unit"]] + list(spec.get("also", []))

def bounties(units: dict[str, dict], pct: int, extra_pcts: tuple[int, ...] = ()) -> tuple[dict[str, int], list[int]]:
    """Kill bounty per unit (pct of cost, rounded up) and the sorted distinct values.

    Each distinct value gets one "+N" popup sprite frame, so the list order is the frame order.
    extra_pcts: commanders' own bounty_pct (Macil's Scavengers): their values get frames too.
    """
    # units.toml bounty = false: a summon nobody is paid for (the Commando's beacon rebels).
    per_unit = {k: 0 if u.get("bounty", True) is False else (u["cost"] * pct + 99) // 100 for k, u in units.items()}
    values = sorted(set(v for v in per_unit.values() if v)
                    | {(u["cost"] * p + 99) // 100 for p in extra_pcts for k, u in units.items() if per_unit[k]})
    if len(values) > 26 * len(POPUP_SPRITES):
        raise SystemExit(f"gen-tables: {len(values)} distinct bounty values; popup sprites {POPUP_SPRITES} hold "
                         f"{26 * len(POPUP_SPRITES)}")
    return per_unit, values

POPUP_SPRITES = ("RSGP", "RSGQ", "RSGR", "RSGS")

TINT_MAX_RANGES = 3     # ranges per tint profile: RS_Tint_Create in rs_core.acs takes exactly this many
TINT_FULL = ("full",)   # the "full" profile: RS_Tint_Create recolours 1:255 desaturated (rs_tint_full)

def parse_tint(owner: str, spec: object) -> tuple[tuple[int, int], ...]:
    """Validate a tint spec ["lo:hi", ...] or "full" and return it as sorted (lo, hi) pairs.

    "full" recolours the whole sprite (TINT_FULL): every index, shading kept.

    Args:
        owner: What the spec belongs to, for error messages.
        spec: The units.toml value.

    Returns:
        The ranges, sorted, so equal sets compare equal.

    Raises:
        SystemExit: The spec is missing, malformed, overlapping or too long.
    """
    if spec == "full":
        return TINT_FULL
    if not isinstance(spec, list) or not spec:
        raise SystemExit(f"gen-tables: {owner} needs tint = [\"lo:hi\", ...] or \"full\"")
    ranges = []
    for item in spec:
        m = re.fullmatch(r"(\d+):(\d+)", str(item))
        lo, hi = (int(m.group(1)), int(m.group(2))) if m else (-1, -1)
        # Index 0 is reserved: RS_Tint_Create pads unused range slots with 0:0 -> black.
        if not (1 <= lo <= hi <= 255):
            raise SystemExit(f"gen-tables: {owner} tint range {item!r} is not lo:hi within 1-255")
        ranges.append((lo, hi))
    ranges.sort()
    if len(ranges) > TINT_MAX_RANGES:
        raise SystemExit(f"gen-tables: {owner} has {len(ranges)} tint ranges; the limit is {TINT_MAX_RANGES}")
    if any(a[1] >= b[0] for a, b in zip(ranges, ranges[1:])):
        raise SystemExit(f"gen-tables: {owner} tint ranges overlap")
    return tuple(ranges)

def tint_profiles(units: dict[str, dict], others: dict[str, list]) -> tuple[list[tuple], dict[str, int], dict[str, int]]:
    """Group tint specs into profiles. The bar profile is always profile 0.

    Returns:
        (profiles, unit key -> profile, other key -> profile)
    """
    if "bar" not in others:
        raise SystemExit("gen-tables: [tint] needs bar = [...] (health bars)")
    profiles: list[tuple] = []

    def index(ranges: tuple) -> int:
        if ranges not in profiles:
            profiles.append(ranges)
        return profiles.index(ranges)

    other_idx = {"bar": index(parse_tint("[tint] bar", others["bar"]))}
    other_idx.update({k: index(parse_tint(f"[tint] {k}", v)) for k, v in others.items() if k != "bar"})
    unit_idx = {k: index(parse_tint(f"unit {k!r}", u.get("tint"))) for k, u in units.items()}
    return profiles, unit_idx, other_idx

def gen_tint_acs(profiles: list[tuple], unit_idx: dict[str, int], other_idx: dict[str, int]) -> list[str]:
    """ACS tint tables: per profile its (lo, hi) pairs, padded with 0:0, and whether it is
    a full tint. Each unit's profile is the unit table's RS_UT_TINT column."""
    rows = []
    for p in profiles:
        ranges = ((1, 255),) if p == TINT_FULL else p
        flat = [v for r in ranges for v in r] + [0, 0] * (TINT_MAX_RANGES - len(ranges))
        rows.append("{ " + ", ".join(map(str, flat)) + " }")
    return [
        f"#define RS_TINT_COUNT {len(profiles)}",
        f"#define RS_TINT_RANGES {TINT_MAX_RANGES}",
        *[f"#define RS_TINT_{k.upper()} {i}" for k, i in other_idx.items()],
        "// lo, hi per range; 0, 0 = unused",
        f"int rs_tint_lohi[RS_TINT_COUNT][{2 * TINT_MAX_RANGES}] = {{ " + ", ".join(rows) + " };",
        "int rs_tint_full[RS_TINT_COUNT] = { " + ", ".join("1" if p == TINT_FULL else "0" for p in profiles) + " };",
    ]

UNIT_COLUMNS = ("COST", "CELLS", "TIER", "AVAIL", "FRONT", "CAT", "BROOD", "RISE", "BASE", "BOUNTY",
                "BOUNTY_FRAME", "ABILITY", "TINT", "MASSIVE", "ARMORED", "BROOD_CAP", "EXPLOSIVE", "HITS_AIR", "TYPES", "HP", "LIMIT",
                "CLOAKUP")
# RS_UT_LIMIT bits (units.toml `unique` / `hero`; rs_economy.acs RS_Unit_Limit).
LIMIT_BITS = {"unique": 1, "hero": 2}

def unit_table(units: dict[str, dict], keys: list[str], cmd_keys: list[str], cats: dict[str, int],
               bounty: dict[str, int], bounty_values: list[int], child, tint_idx: dict[str, int],
               traits: dict[str, tuple[int, int, int, str, int]], upgrades: dict[str, dict]) -> list[str]:
    """The per-unit int table rs_unit_tab[RS_UNIT_COUNT][len(UNIT_COLUMNS)] and its column defines.

    Columns: COST gold; CELLS footprint; TIER; AVAIL bit RS_CMD_* set = that commander's roster
    has the unit ("core" sets every bit); FRONT 1 = melee-only engager (AI front rows); CAT
    upgrade category; BROOD / RISE RS_Brood_Spawn children (mode 0 capped per owner / mode 1 on
    death), -1 none; BASE the base unit of a variant (units.toml variant_of), -1 = buyable;
    BOUNTY gold per kill and BOUNTY_FRAME its popup frame; ABILITY index, -1 none; TINT profile;
    MASSIVE 1 = attr "Massive" (immune to disables such as the Protector Drone's shrink, rs_shrink.acs);
    ARMORED 1 = attr "Armored" or "Massive" (ARMORED_ATTRS: the AI's scouting, rs_ai.acs);
    BROOD_CAP units.toml `brood_cap`: live brood the owner may have before this unit stops
    spawning, 0 = no cap, -1 = rs_brood.acs RS_BROOD_CAP; EXPLOSIVE bit 1 = its attacks deal Explosive
    damage, bit 2 = its own blasts do (explosive_bits); TYPES TYPE_BITS (units.toml [types]); HITS_AIR 1 = it can hit flyers (not is_skyblind). The last two feed
    the unit info under the crosshair (rs_hud.acs RS_Hud_Look). HP full health (unit_hp), shown on the
    ARMY page's unit panel. LIMIT LIMIT_BITS: 1 = units.toml `unique` (one per player's board),
    2 = `hero` (counts against the commander's hero_cap). CLOAKUP the upgrade index a units.toml
    `cloak = "<key>"` needs before the unit cloaks (rs_cloak.acs), -1 = none (no cloak, or `cloak = true`).
    """
    up_keys = list(upgrades)
    for k in keys:
        c = units[k].get("cloak")
        if isinstance(c, str) and (c not in upgrades or k not in upgrade_units(upgrades[c])):
            raise SystemExit(f"gen-tables: unit {k!r} cloak {c!r} is not an upgrade that covers it")
    def row(k: str) -> list[int]:
        u = units[k]
        return [u["cost"], u["cells"], u["tier"], avail_mask(u, cmd_keys), 1 if u.get("front") else 0, cats[k],
                child(k, "brood"), child(k, "rise"), keys.index(u["variant_of"]) if u.get("variant_of") else -1,
                bounty[k], bounty_values.index(bounty[k]) if bounty[k] else 0,
                list(ABILITIES).index(u["ability"]) if u.get("ability") else -1, tint_idx[k],
                1 if u["attr"] == "Massive" else 0, 1 if u["attr"] in ARMORED_ATTRS else 0,
                int(u.get("brood_cap", -1)), traits[k][0], traits[k][1], traits[k][2], traits[k][4],
                sum(bit for name, bit in LIMIT_BITS.items() if u.get(name)),
                up_keys.index(u["cloak"]) if isinstance(u.get("cloak"), str) else -1]
    return ([f"#define RS_UT_{c} {i}" for i, c in enumerate(UNIT_COLUMNS)]
            + [f"#define RS_TYPE_{name.upper()} {bit}" for name, bit in TYPE_BITS.items()]
            + [f"#define RS_UL_{name.upper()} {bit}" for name, bit in LIMIT_BITS.items()]
            + ["// Damage taken per type (damage_taken), shown under the crosshair (rs_hud.acs).",
               "str rs_unit_resist[RS_UNIT_COUNT] = { " + ", ".join(f'"{traits[k][3]}"' for k in keys) + " };"]
            + [f"int rs_unit_tab[RS_UNIT_COUNT][{len(UNIT_COLUMNS)}] = {{ "
               + ", ".join("{ " + ", ".join(map(str, row(k))) + " }" for k in keys) + " };"])

def avail_list(u: dict) -> list[str]:
    """A unit's `avail`: one commander key, or a list of them (units several commanders share).

    Some commanders share units across rosters. An empty list disables purchases.
    """
    avail = u["avail"]
    return list(avail) if isinstance(avail, list) else [avail]

def avail_mask(u: dict, cmd_keys: list[str]) -> int:
    """Bit mask of the commanders (RS_CMD_* index) whose roster has the unit."""
    if "core" in avail_list(u):
        return (1 << len(cmd_keys)) - 1
    return sum(1 << cmd_keys.index(c) for c in avail_list(u))

# Games whose commanders the server can switch off (src/CVARINFO rs_commanders_allow<race>;
# rs_core.acs RS_Cmd_Allowed): commander race -> the name on MATCH SETUP's GAMES row.
RACE_NAMES = {"doom": "Doom", "duke": "Duke", "heretic": "Heretic", "hexen": "Hexen",
              "chex": "Chex", "strife": "Strife", "quake": "Quake"}

def race_tables(commanders: dict[str, dict], cmd_keys: list[str]) -> tuple[list[str], list[int]]:
    """The per-game commander switches: the ACS table of game names and CVARs, and each commander's game index.

    Raises:
        SystemExit: a commander's race has no name here, or src/CVARINFO lacks a game's CVAR.
    """
    for c in cmd_keys:
        if commanders[c].get("race") not in RACE_NAMES:
            raise SystemExit(f"gen-tables: commander {c!r} race {commanders[c].get('race')!r} is not in RACE_NAMES")
    races = [r for r in RACE_NAMES if any(commanders[c]["race"] == r for c in cmd_keys)]
    cvarinfo = (Path(__file__).resolve().parent.parent / "src" / "CVARINFO").read_text()
    for r in races:
        if f"server bool rs_commanders_allow{r} " not in cvarinfo:
            raise SystemExit(f"gen-tables: src/CVARINFO has no 'server bool rs_commanders_allow{r}'")
    return [
        f"#define RS_RACE_COUNT {len(races)}",
        # One table, and the commander's game is a column of rs_cmd_tab: ACS allows 128 map
        # variables and riftstrike.acs is at that limit.
        "#define RS_RT_NAME 0", "#define RS_RT_CVAR 1",
        "str rs_race_tab[RS_RACE_COUNT][2] = { " + ", ".join(
            f'{{ "{RACE_NAMES[r]}", "rs_commanders_allow{r}" }}' for r in races) + " };",
    ], [races.index(commanders[c]["race"]) for c in cmd_keys]

def gen_acs(units: dict[str, dict], commanders: dict[str, dict], cats: dict[str, int],
            bounty: dict[str, int], bounty_values: list[int], upgrades: dict[str, dict],
            tints: tuple[list[tuple], dict[str, int], dict[str, int]], traits: dict[str, tuple[int, int, int, str, int]]) -> str:
    """Generate the ACS unit, commander and unit-upgrade tables (traits: unit_table EXPLOSIVE, HITS_AIR, TYPES, resist, HP)."""
    keys = list(units)
    n = len(keys)
    cmd_keys = list(commanders)
    if len(cmd_keys) > 31:
        raise SystemExit("gen-tables: RS_UT_AVAIL is a 31-bit commander mask; too many commanders")
    for c in cmd_keys:
        if commanders[c].get("hidden") and not all(commanders[d].get("hidden") for d in cmd_keys[cmd_keys.index(c):]):
            raise SystemExit(f"gen-tables: hidden commander {c!r} must come after every shown commander")
        if commanders[c].get("icon") not in units:
            raise SystemExit(f"gen-tables: commander {c!r} icon {commanders[c].get('icon')!r} is not a unit")
        if int(commanders[c].get("hero_cap", 0)) < 0:
            raise SystemExit(f"gen-tables: commander {c!r} hero_cap must be 0 (no cap) or more")
    for k in keys:
        for c in avail_list(units[k]):
            if c != "core" and c not in commanders:
                raise SystemExit(f"gen-tables: unit {k!r} avail {c!r} is not a commander")
        for spawn_field in ("brood", "rise"):
            if units[k].get(spawn_field) is not None and units[k][spawn_field] not in units:
                raise SystemExit(f"gen-tables: unit {k!r} {spawn_field} {units[k][spawn_field]!r} is not a unit")
        for target in units[k].get("counters", []):
            if target not in units:
                raise SystemExit(f"gen-tables: unit {k!r} counters {target!r} is not a unit")
    counter_pairs = [keys.index(k) * 1024 + keys.index(t) for k in keys for t in units[k].get("counters", [])]

    def child(k: str, spawn_field: str) -> int:
        """Unit index a unit spawns through RS_Brood_Spawn (rs_brood.acs), or -1."""
        return keys.index(units[k][spawn_field]) if units[k].get(spawn_field) else -1

    def arr(kind: str, name: str, vals: list) -> str:
        body = ", ".join(f'"{v}"' if kind == "str" else str(v) for v in vals)
        return f"{kind} {name}[RS_UNIT_COUNT] = {{ {body} }};"

    lines = ["// Generated by tools/gen-tables.py from tools/units.toml - do not edit.",
             f"#define RS_UNIT_COUNT {n}"]
    lines += [f"#define RS_U_{k.upper()} {i}" for i, k in enumerate(keys)]
    lines += [
        arr("str", "rs_unit_name", [units[k]["name"] for k in keys]),
        arr("str", "rs_unit_class_red", [f"RS_{k.capitalize()}_Red" for k in keys]),
        arr("str", "rs_unit_class_blue", [f"RS_{k.capitalize()}_Blue" for k in keys]),
        # Every per-unit int in one table: ACS allows a module only 128 map variables, so the
        # columns share one (read as rs_unit_tab[unit][RS_UT_<COLUMN>]).
        *unit_table(units, keys, cmd_keys, cats, bounty, bounty_values, child, tints[1], traits, upgrades),
        f"#define RS_ABILITY_COUNT {len(ABILITIES)}",
        # Melee Frenzy as shown on the Research page: + this % attack rate (FRENZY_PCT of the tics).
        f"#define RS_FRENZY_RATE {round((100 / FRENZY_PCT - 1) * 20) * 5}",
        *[f"#define RS_AB_{a.upper()} {i}" for i, a in enumerate(ABILITIES)],
        "str rs_ability_name[RS_ABILITY_COUNT] = { " + ", ".join(f'"{a["name"]}"' for a in ABILITIES.values()) + " };",
        "str rs_ability_upgrade[RS_ABILITY_COUNT] = { " + ", ".join(f'"{a.get("upgrade", "")}"' for a in ABILITIES.values()) + " };",
        "str rs_ability_detail[RS_ABILITY_COUNT] = { " + ", ".join(f'"{a.get("detail", "")}"' for a in ABILITIES.values()) + " };",
        "str rs_ability_token[RS_ABILITY_COUNT] = { " + ", ".join(f'"{res_token(k)}"' for k in ABILITIES) + " };",
        "int rs_ability_cost[RS_ABILITY_COUNT] = { " + ", ".join(str(a["research"]) for a in ABILITIES.values()) + " };",
        # Board notes (units.toml `note`): a function, since a str table would be one more of the
        # module's 128 map variables.
        "function str RS_Unit_Note (int unit)", "{",
        *[f'\tif (unit == {i}) return "{units[k]["note"]}";' for i, k in enumerate(keys) if units[k].get("note")],
        '\treturn "";', "}",
        f"#define RS_CMD_COUNT {len(cmd_keys)}",
        # Pickable commanders: MATCH SETUP's picker, Random and the default seat assignment use
        # the first RS_CMD_PICK; `hidden = true` ones (listed last) stay reachable through
        # rs_cmd_red / rs_cmd_blue for tests.
        f"#define RS_CMD_PICK {sum(1 for c in cmd_keys if not commanders[c].get('hidden'))}",
        *[f"#define RS_CMD_{c.upper()} {i}" for i, c in enumerate(cmd_keys)],
        "str rs_cmd_name[RS_CMD_COUNT] = { " + ", ".join(f'"{commanders[c]["name"]}"' for c in cmd_keys) + " };",
        *race_tables(commanders, cmd_keys)[0],
        # Board icon (graphic RSI<unit>) that shows each commander on the MATCH SETUP picker.
        "int rs_cmd_icon[RS_CMD_COUNT] = { " + ", ".join(str(keys.index(commanders[c]["icon"])) for c in cmd_keys) + " };",
        # Hero rules per commander (units.toml hero_cap, first_half; rs_economy.acs RS_Unit_Limit,
        # RS_Unit_Price): HEROCAP `hero` units a player may place, 0 = no cap; FIRSTHALF 1 = the
        # first `hero` unit a player places costs half.
        # BOUNTY: the commander's kill bounty % (units.toml commander bounty_pct; 0 = [economy]
        # bounty_pct). RACE: the commander's game, an index of rs_race_tab.
        "#define RS_CT_HEROCAP 0", "#define RS_CT_FIRSTHALF 1", "#define RS_CT_BOUNTY 2", "#define RS_CT_RACE 3",
        "int rs_cmd_tab[RS_CMD_COUNT][4] = { " + ", ".join(
            f"{{ {int(commanders[c].get('hero_cap', 0))}, {1 if commanders[c].get('first_half') else 0}, "
            f"{int(commanders[c].get('bounty_pct', 0))}, {race} }}"
            for c, race in zip(cmd_keys, race_tables(commanders, cmd_keys)[1])) + " };",
        # The popup value of each frame (rs_economy.acs RS_Popup_Frame).
        f"#define RS_POPUP_COUNT {len(bounty_values)}",
        "int rs_popup_value[RS_POPUP_COUNT] = { " + ", ".join(map(str, bounty_values)) + " };",
        *gen_tint_acs(*tints),
        f"#define RS_AI_COUNTER_PAIRS {len(counter_pairs)}",
        f"int rs_ai_counter[{max(1, len(counter_pairs))}] = {{ " + ", ".join(map(str, counter_pairs or [0])) + " };",
    ]
    up_keys = list(upgrades)
    # ACC rejects a zero-length array, so an empty upgrade list still occupies one unused slot.
    if not up_keys:
        lines += ["#define RS_UNITUP_COUNT 0"]
    else:
        lines += [
            f"#define RS_UNITUP_COUNT {len(up_keys)}",
            "str rs_unitup_name[RS_UNITUP_COUNT] = { " + ", ".join(f'"{upgrades[k]["name"]}"' for k in up_keys) + " };",
            "str rs_unitup_detail[RS_UNITUP_COUNT] = { " + ", ".join(f'"{upgrades[k]["detail"]}"' for k in up_keys) + " };",
            "str rs_unitup_token[RS_UNITUP_COUNT] = { " + ", ".join(f'"{up_token(k)}"' for k in up_keys) + " };",
            # Per-upgrade ints in one table (rs_unitup_tab[up][RS_UU_<COLUMN>]): COST gold, UNIT the
            # unit it is listed under, SPEED % of the unit's Speed once bought (0 = not a speed
            # upgrade), INTO the unit a variant or morph upgrade turns it into (-1 = neither),
            # MORPH 1 = a per-unit morph on the FORM board (COST = INTO's cost - UNIT's, morph_cost)
            # rather than a Research-page purchase. Morphs keep their index and RS_Upg_<Key> token.
            # ARMOR % less damage taken (kind "armor", armor_pct; 0 = not one): the ARMY panel's effective HP.
            # TIER the tier the buyer needs (units.toml upgrade `tier`, 0 = none; a variant or morph
            # also needs its unit's tier, rs_research.acs RS_UnitUp_Tier).
            "#define RS_UU_COST 0", "#define RS_UU_UNIT 1", "#define RS_UU_SPEED 2", "#define RS_UU_INTO 3",
            "#define RS_UU_MORPH 4", "#define RS_UU_ARMOR 5", "#define RS_UU_TIER 6",
            "int rs_unitup_tab[RS_UNITUP_COUNT][7] = { " + ", ".join(
                "{ " + ", ".join(str(v) for v in (
                    int(upgrades[k]["cost"]), keys.index(upgrades[k]["unit"]),
                    int(upgrades[k].get("speed_pct", 0)) if upgrades[k]["kind"] == "speed" else 0,
                    keys.index(upgrades[k]["into"]) if upgrades[k]["kind"] in INTO_KINDS else -1,
                    1 if upgrades[k]["kind"] == "morph" else 0,
                    int(upgrades[k].get("armor_pct", 0)) if upgrades[k]["kind"] == "armor" else 0,
                    int(upgrades[k].get("tier", 0)))) + " }"
                for k in up_keys) + " };",
            "// rs_unitup_covers[up * RS_UNIT_COUNT + unit] = 1: the upgrade applies to that unit (`unit` + `also`)",
            f"int rs_unitup_covers[{len(up_keys) * len(keys)}] = {{ "
            + ", ".join("1" if u in upgrade_units(upgrades[k]) else "0" for k in up_keys for u in keys) + " };",
        ]
    return "\n".join(lines) + "\n"

GUIDE_ROLE_MAX = 110      # characters: two lines of the page's header (units.toml commander `role`)
GUIDE_PASSIVE_MAX = 135   # characters: two lines (`passive`)
# What the page's body holds (rs_guide.acs: RS_GUIDE_ROWS_MAX rows of RS_GUIDE_ROW_H under
# RS_GUIDE_TIERS_MAX tier headings). A bigger roster stops the build: the page needs paging first.
GUIDE_ROWS_MAX = 14
GUIDE_TIERS_MAX = 3

def guide_text(cmd: str, spec: dict, field_name: str, limit: int, values: dict[str, int]) -> str:
    """A commander's `role` or `passive` for the guide page, checked to fit it.

    Args:
        cmd: Commander key (for the error text).
        spec: Its units.toml block.
        field_name: "role" or "passive".
        limit: Most characters the page's header has room for.
        values: What {bounty_pct} and {base_bounty_pct} stand for.

    Returns:
        The text as an ACS string literal's content.

    Raises:
        SystemExit: The field is missing, empty, too long, more than one line, names an unknown
            {placeholder}, or holds a character an ACS string literal cannot.
    """
    raw = spec.get(field_name)
    if not isinstance(raw, str) or not raw.strip():
        raise SystemExit(f"gen-tables: commander {cmd!r} needs {field_name} (one sentence for the F1 Commander Guide)")
    try:
        text = raw.strip().format_map(values)
    except (KeyError, IndexError, ValueError) as err:
        raise SystemExit(f"gen-tables: commander {cmd!r} {field_name}: bad placeholder {err} "
                         f"(known: {', '.join(values)})") from err
    if any(ch in text for ch in '"\\\n'):
        raise SystemExit(f"gen-tables: commander {cmd!r} {field_name} must be one line without \" or \\")
    if len(text) > limit:
        raise SystemExit(f"gen-tables: commander {cmd!r} {field_name} is {len(text)} characters; "
                         f"the guide page holds {limit}")
    return text

def guide_rows(cmd: str, units: dict[str, dict], upgrades: dict[str, dict]) -> tuple[int, int]:
    """Roster rows and tier headings of a commander's guide page.

    Counted as rs_guide.acs RS_Guide_Roster lists them: the commander's buyable units, each
    followed by the units its variant and morph upgrades turn it into.
    """
    own = [k for k, u in units.items()
           if not u.get("variant_of") and (cmd in avail_list(u) or "core" in avail_list(u))]
    into = sum(1 for spec in upgrades.values() if spec.get("kind") in INTO_KINDS and spec.get("unit") in own)
    return len(own) + into, len({int(units[k]["tier"]) for k in own})

def guide_check(units: dict[str, dict], commanders: dict[str, dict], upgrades: dict[str, dict],
                games: dict[str, str]) -> None:
    """Stop the build when the guide could not show a commander.

    Raises:
        SystemExit: A commander's race has no [games] title, or its roster has more rows or
            tiers than one page holds.
    """
    for title in games.values():
        if not isinstance(title, str) or not title.strip() or '"' in title or "\\" in title:
            raise SystemExit(f"gen-tables: [games] title {title!r} must be text without \" or \\")
    for c, spec in commanders.items():
        if spec.get("race") not in games:
            raise SystemExit(f"gen-tables: commander {c!r} race {spec.get('race')!r} has no [games] title")
        if '"' in spec["name"] or "\\" in spec["name"]:
            raise SystemExit(f"gen-tables: commander {c!r} name must not hold \" or \\ (the guide's menu quotes it)")
        rows, tiers = guide_rows(c, units, upgrades)
        if rows > GUIDE_ROWS_MAX or tiers > GUIDE_TIERS_MAX:
            raise SystemExit(f"gen-tables: commander {c!r} has {rows} roster rows in {tiers} tiers; the F1 guide "
                             f"page holds {GUIDE_ROWS_MAX} in {GUIDE_TIERS_MAX} (give rs_guide.acs a second page)")

def gen_guide_acs(commanders: dict[str, dict], games: dict[str, str], base_bounty_pct: int) -> str:
    """The guide's generated ACS: RS_Guide_Game / _Role / _Passive (cmd) and the page's row limits."""
    cmd_keys = list(commanders)

    def chain(name: str, text_of: dict[str, str]) -> list[str]:
        """An ACS function returning text_of[commander] by RS_CMD_* index ("" for none)."""
        by_text: dict[str, list[int]] = {}
        for i, c in enumerate(cmd_keys):
            if text_of[c]:
                by_text.setdefault(text_of[c], []).append(i)
        return [f"function str {name} (int cmd)", "{",
                *[f"\tif ({' || '.join(f'cmd == {i}' for i in idx)}) return \"{text}\";" for text, idx in by_text.items()],
                '\treturn "";', "}"]

    role, passive = {}, {}
    for c, spec in commanders.items():
        values = {"bounty_pct": int(spec.get("bounty_pct", base_bounty_pct)), "base_bounty_pct": base_bounty_pct}
        role[c] = guide_text(c, spec, "role", GUIDE_ROLE_MAX, values)
        passive[c] = guide_text(c, spec, "passive", GUIDE_PASSIVE_MAX, values) if "passive" in spec else ""
    return "\n".join([
        "// F1 Commander Guide (src/acs/inc/rs_guide.acs): what the tables above do not carry.",
        f"#define RS_GUIDE_ROWS_MAX {GUIDE_ROWS_MAX}",
        f"#define RS_GUIDE_TIERS_MAX {GUIDE_TIERS_MAX}",
        *chain("RS_Guide_Game", {c: games[commanders[c]["race"]].strip() for c in cmd_keys}),
        *chain("RS_Guide_Role", role),
        *chain("RS_Guide_Passive", passive),
    ]) + "\n"


def build_tables(path: Path) -> str:
    """Validate authored data and return ACS declarations for a source-only build."""
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    units, commanders = data["unit"], data["commander"]
    upgrades = data.get("upgrade", {})
    # Every commander can answer cloak: one unit of its roster is a detector (units.toml `detector`).
    for c in commanders:
        if not any(u.get("detector") and (c in avail_list(u) or "core" in avail_list(u)) for u in units.values()):
            raise SystemExit(f"gen-tables: commander {c!r} has no unit with detector = true")
    for name, spec in upgrades.items():
        if spec.get("unit") not in units:
            raise SystemExit(f"gen-tables: upgrade {name!r} unit {spec.get('unit')!r} is not a unit")
        if spec.get("kind") in INTO_KINDS:
            into = spec.get("into")
            if into not in units or units[into].get("variant_of") != spec["unit"]:
                raise SystemExit(f"gen-tables: upgrade {name!r} into {into!r} must be a unit with variant_of = {spec['unit']!r}")
            if spec["kind"] == "morph":
                if "cost" in spec:
                    raise SystemExit(f"gen-tables: morph {name!r} must not set cost: it is {into}'s cost - {spec['unit']}'s (morph_cost)")
                spec["cost"] = morph_cost(units, spec)
        elif spec.get("kind") not in UPGRADE_KINDS:
            # token: the unit only receives RS_Upg_<Key>; its base actor reads it (e.g. a bigger blast)
            raise SystemExit(f"gen-tables: upgrade {name!r} kind {spec.get('kind')!r} is not one of {', '.join(UPGRADE_KINDS + INTO_KINDS)}")
        for also in spec.get("also", []):
            if also not in units:
                raise SystemExit(f"gen-tables: upgrade {name!r} also {also!r} is not a unit")
        if spec["kind"] == "speed" and not (100 < int(spec.get("speed_pct", 0)) <= 400):
            raise SystemExit(f"gen-tables: upgrade {name!r} speed_pct must be 101-400")
        for field_name in ("name", "detail", "cost"):
            if field_name not in spec:
                raise SystemExit(f"gen-tables: upgrade {name!r} needs {field_name}")
        if spec["kind"] == "attack_speed" and not (1 <= int(spec.get("speed_pct", 0)) < 100):
            raise SystemExit(f"gen-tables: upgrade {name!r} speed_pct must be 1-99")
        if spec["kind"] == "regen" and (int(spec.get("heal", 0)) < 1 or int(spec.get("every", 0)) < 1):
            raise SystemExit(f"gen-tables: upgrade {name!r} needs heal >= 1 and every >= 1")
        if spec["kind"] == "lifesteal" and not (1 <= int(spec.get("pct", 0)) <= 100):
            raise SystemExit(f"gen-tables: upgrade {name!r} pct must be 1-100 (% of each melee hit healed)")
        if spec["kind"] == "armor" and not (1 <= int(spec.get("armor_pct", 0)) <= 90):
            raise SystemExit(f"gen-tables: upgrade {name!r} armor_pct must be 1-90 (% less damage taken)")
        if spec["kind"] == "dot" and not (int(spec.get("dot_damage", 0)) >= 1 and 1 <= int(spec.get("dot_period", 0))
                                          <= int(spec.get("dot_tics", 0))):
            raise SystemExit(f"gen-tables: upgrade {name!r} needs dot_damage >= 1 and 1 <= dot_period <= dot_tics")
    bounty, bounty_values = bounties(units, int(data["economy"]["bounty_pct"]),
                                     tuple(sorted({int(c["bounty_pct"]) for c in commanders.values() if c.get("bounty_pct")})))

    # Preserve table width and column order for the ACS compiler. No engine
    # states are available to determine ground attack type, splash, anti-air
    # capability, damage resistances or inherited health.
    types = unit_type_bits(data.get("types", {}), units)
    categories = {k: unit_cat(u, has_missile=False) for k, u in units.items()}
    traits = {k: (0, 0, types[k], "", u.get("hp", 0)) for k, u in units.items()}
    tints = tint_profiles(units, data.get("tint", {}))
    games = data.get("games", {})
    guide_check(units, commanders, upgrades, games)
    return (
        "// Interface check only. Actor-dependent fields use stand-ins.\n"
        + gen_acs(units, commanders, categories, bounty, bounty_values, upgrades, tints, traits)
        + gen_guide_acs(commanders, games, int(data["economy"]["bounty_pct"]))
    )


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Usage: gen-tables.py <units.toml> <rs_units.acs>")
    Path(sys.argv[2]).write_text(build_tables(Path(sys.argv[1])), encoding="utf-8")
