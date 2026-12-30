#!/usr/bin/env python3
"""Write build/gen/rs_ai_plans.acs for rs_ai.acs.

Usage: gen-ai-plans.py <ai-strategies.toml> <build-orders.toml> <rs_units.acs> <out.acs>
       gen-ai-plans.py --keys <ai-strategies.toml> <build-orders.toml>
           prints "doctrine <index> <key>" and "order <index> <key>" lines

Names in build orders resolve against the generated rs_units.acs (unit defines and name
arrays), so a typo fails the build instead of doing nothing in a match.
"""

from __future__ import annotations

import os
import re
import sys
import tomllib
from pathlib import Path

STYLES = {"random": 0, "rusher": 1, "economist": 2, "technologist": 3, "balanced": 4}
FIELDS = [("style", 0), ("tier_w", 0), ("low_w", 0), ("air_w", 0), ("melee_w", 0), ("ranged_w", 0),
          ("mass_w", 4), ("mass_cap", 6), ("goal_pct", 25), ("max_gas", 99), ("max_tier", 99),
          ("unitup_x", 3), ("counter_pct", 100)]
# Build-order item kinds (rs_ai.acs RS_OI_*).
KIND_UNIT, KIND_GAS, KIND_TIER, KIND_UPGRADE, KIND_UNITUP, KIND_RESEARCH = range(6)
UPGRADES = {"melee": 0, "ranged": 1, "air": 2, "ground-armor": 3, "air-armor": 4, "carapace": 5, "frenzy": 6}
MAX_COUNT = 63          # item encoding: 6 bits of count
MAX_ARG = 1023          # 10 bits of argument

def acs_str(text: str) -> str:
    """An ACS string literal."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'

def norm(text: str) -> str:
    """Lower case without spaces, dashes or underscores: "Shotgun Guy" == "shotgunguy" == "SHOTGUN_GUY"."""
    return re.sub(r"[\s_\-']", "", text).lower()

def read_units(path: Path) -> tuple[dict[str, int], dict[str, int], dict[str, int]]:
    """Unit, unit-upgrade and ability indices by normalised key and name, from rs_units.acs."""
    text = path.read_text()
    units = {norm(m[1]): int(m[2]) for m in re.finditer(r"^#define RS_U_(\w+) (\d+)$", text, re.M)}

    def names(array: str) -> list[str]:
        m = re.search(rf"^str {array}\[\w+\] = {{(.*)}};$", text, re.M)
        if not m:
            raise SystemExit(f"gen-ai-plans: {array} not found in {path}")
        return re.findall(r'"((?:[^"\\]|\\.)*)"', m[1])

    for i, name in enumerate(names("rs_unit_name")):
        units.setdefault(norm(name), i)
    unitups: dict[str, int] = {}
    for i, name in enumerate(names("rs_unitup_name")):
        unitups.setdefault(norm(name), i)
    abilities: dict[str, int] = {}
    for i, name in enumerate(names("rs_ability_name")):
        abilities.setdefault(norm(name), i)
    return units, unitups, abilities

def encode(wave: int, kind: int, arg: int, count: int) -> int:
    """One build-order item as an int: wave, kind, argument and count (rs_ai.acs RS_AI_OrderItem)."""
    return ((wave * 8 + kind) * (MAX_ARG + 1) + arg) * (MAX_COUNT + 1) + count

def parse_item(item: str, where: str, units: dict, unitups: dict, abilities: dict) -> tuple[int, int, int]:
    """(kind, argument, count) of one item string."""
    words = item.strip()
    low = words.lower()
    if low == "gas":
        return KIND_GAS, 0, 1
    if low == "tier":
        return KIND_TIER, 0, 1
    head, _, rest = words.partition(" ")
    if head.lower() == "upgrade":
        if rest.strip().lower() not in UPGRADES:
            raise SystemExit(f"gen-ai-plans: {where}: unknown upgrade '{rest}' (one of {', '.join(UPGRADES)})")
        return KIND_UPGRADE, UPGRADES[rest.strip().lower()], 1
    if head.lower() == "unitup":
        if norm(rest) not in unitups:
            raise SystemExit(f"gen-ai-plans: {where}: unknown unit upgrade '{rest}'")
        return KIND_UNITUP, unitups[norm(rest)], 1
    if head.lower() == "research":
        if norm(rest) not in abilities:
            raise SystemExit(f"gen-ai-plans: {where}: unknown ability '{rest}'")
        return KIND_RESEARCH, abilities[norm(rest)], 1
    m = re.fullmatch(r"(.+?)(?:\s+x(\d+))?", words, re.I)
    name, count = m[1], int(m[2] or 1)
    if norm(name) not in units:
        raise SystemExit(f"gen-ai-plans: {where}: unknown unit '{name}'")
    if not 1 <= count <= MAX_COUNT:
        raise SystemExit(f"gen-ai-plans: {where}: count must be 1-{MAX_COUNT}")
    return KIND_UNIT, units[norm(name)], count

def load(strategies: Path, orders: Path) -> tuple[list[dict], list[dict]]:
    """The doctrine and order tables, checked."""
    docs = tomllib.loads(strategies.read_text()).get("doctrine", [])
    if not docs or docs[0].get("key") != "balanced":
        raise SystemExit("gen-ai-plans: the first doctrine must be 'balanced' (the default)")
    ords = tomllib.loads(orders.read_text()).get("order", []) if orders.exists() else []
    without = set(filter(None, os.environ.get("RS_WITHOUT", "").split(",")))
    ords = [o for o in ords if o.get("requires") not in without]
    keys = [d["key"] for d in docs] + [o["key"] for o in ords]
    if len(set(keys)) != len(keys):
        raise SystemExit("gen-ai-plans: strategy and order keys must be unique together")
    return docs, ords

def main() -> int:
    """Entry point."""
    if len(sys.argv) == 4 and sys.argv[1] == "--keys":
        docs, ords = load(Path(sys.argv[2]), Path(sys.argv[3]))
        for i, d in enumerate(docs):
            print(f"doctrine {i} {d['key']}")
        for i, o in enumerate(ords):
            print(f"order {i + 1} {o['key']}")
        return 0
    if len(sys.argv) != 5:
        print(__doc__, file=sys.stderr)
        return 2
    docs, ords = load(Path(sys.argv[1]), Path(sys.argv[2]))
    units, unitups, abilities = read_units(Path(sys.argv[3]))
    doc_index = {d["key"]: i for i, d in enumerate(docs)}

    rows = []
    for d in docs:
        row = []
        for name, default in FIELDS:
            value = d.get(name, default)
            if name == "style":
                if value not in STYLES and value != 0:
                    raise SystemExit(f"gen-ai-plans: doctrine {d['key']}: style must be one of {', '.join(STYLES)}")
                value = STYLES.get(value, 0)
            row.append(int(value))
        rows.append(row)

    items: list[int] = []
    order_rows = []
    for o in ords:
        then = o.get("then", "balanced")
        if then not in doc_index:
            raise SystemExit(f"gen-ai-plans: order {o['key']}: then = '{then}' is not a strategy key")
        first = len(items)
        for w, wave_items in enumerate(o.get("waves", []), start=1):
            for item in wave_items:
                kind, arg, count = parse_item(item, f"order {o['key']} wave {w} '{item}'", units, unitups, abilities)
                items.append(encode(w, kind, arg, count))
        order_rows.append((doc_index[then], first, len(items) - first, len(o.get("waves", []))))
    if not items:
        items = [0]

    out = [
        "// Generated by tools/gen-ai-plans.py from tools/ai-strategies.toml and tools/build-orders.toml. Do not edit.",
        f"#define RS_DOCTRINES {len(docs)}",
        f"#define RS_DC_FIELDS {len(FIELDS)}",
        f"str rs_doc_name[RS_DOCTRINES] = {{ {', '.join(acs_str(d.get('name', d['key'])) for d in docs)} }};",
        "int rs_doc_tab[RS_DOCTRINES][RS_DC_FIELDS] = { " + ", ".join("{ " + ", ".join(map(str, r)) + " }" for r in rows) + " };",
        f"#define RS_ORDERS {len(ords)}",
        f"#define RS_ORDER_ITEM_N {len(items)}",            # not RS_ORDER_ITEMS: ACC names ignore case
        f"str rs_order_name[RS_ORDERS + 1] = {{ {', '.join([acs_str(o.get('name', o['key'])) for o in ords] + [acs_str('-')])} }};",
        "// then (doctrine), first item, item count, waves scripted",
        "int rs_order_tab[RS_ORDERS + 1][4] = { " + ", ".join("{ " + ", ".join(map(str, r)) + " }" for r in order_rows + [(0, 0, 0, 0)]) + " };",
        "int rs_order_items[RS_ORDER_ITEM_N] = { " + ", ".join(map(str, items)) + " };",
    ]
    Path(sys.argv[4]).write_text("\n".join(out) + "\n")
    print(f"gen-ai-plans: {len(docs)} strategies, {len(ords)} build orders ({len(items)} items) -> {sys.argv[4]}")
    return 0

if __name__ == "__main__":
    sys.exit(main())
