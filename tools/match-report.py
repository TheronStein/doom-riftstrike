#!/usr/bin/env python3
"""Summarise played matches for review: you vs the AI, wave by wave, and trends across games.

Usage:
  match-report.py <match.log>            write <match>.md next to the log, print a short summary
  match-report.py --trends [<dir>]       one table over every match-*.log in <dir> (default build/matches)

The game writes RSLOG lines when rs_log is on. Lines used:
  RSLOG wave=<n> slot=<s> <ai|player N> cmd=<name> gold=<g> income/min=<i> tier=<t> geysers=<a>/<b> army=<n>
  RSLOG form wave=<n> slot=<s> units=<name>,<name>,...
  RSLOG t=<sec> <Red|Blue> alive=<n> fight=<n> ... bastion=<hp> citadel=<hp>
  RSLOG winner=<Red|Blue> wave=<n>
  RSLOG buy wave=<n> slot=<s> kind=<unit|sell|upgrade|unitup|research|tier|geyser> cost=<g> gold=<left> name=<name>
  RSLOG ai slot=<s> personality=<style> skill=<n>
  RSLOG final-battle limit=<s> | round=<n> t=<s> spawned red=<n> blue=<n> | round=<n> t=<s> result=<Red|Blue|draw> survivors=<n>
Slots 0-2 are Red, 3-5 Blue.
"""

from __future__ import annotations

import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

WAVE_RE = re.compile(r"RSLOG wave=(\d+) slot=(\d+) (ai|player \d+) cmd=(.+?) gold=(-?\d+) "
                     r"income/min=(\d+) tier=(\d+) geysers=(\d+)/(\d+) army=(\d+)")
FORM_RE = re.compile(r"RSLOG form wave=(\d+) slot=(\d+) units=(.*)")
TICK_RE = re.compile(r"RSLOG t=(\d+) (Red|Blue) alive=(\d+) fight=(\d+).*?bastion=(-?\d+) citadel=(-?\d+)")
WIN_RE = re.compile(r"RSLOG winner=(Red|Blue) wave=(\d+)")
AI_RE = re.compile(r"RSLOG ai slot=(\d+) personality=(\w+) skill=(\d+)")
FB_LIMIT_RE = re.compile(r"RSLOG final-battle limit=(\d+)")
FB_SPAWN_RE = re.compile(r"RSLOG final-battle round=(\d+) t=(\d+) spawned red=(\d+) blue=(\d+)")
BUY_RE = re.compile(r"RSLOG buy wave=(\d+) slot=(\d+) kind=(\w+) cost=(-?\d+) gold=(-?\d+) name=(.*)")
OPENING_WAVES = 3                         # --trends: an opening is what a side bought before these waves
FB_RESULT_RE = re.compile(r"RSLOG final-battle round=(\d+) t=(\d+) result=(\w+) survivors=(\d+)")
SLOTS_PER_TEAM = 3

def team_of(slot: int) -> str:
    """Team name of a slot (0-2 Red, 3-5 Blue)."""
    return "Red" if slot < SLOTS_PER_TEAM else "Blue"

@dataclass
class Seat:
    """One slot's record over a match."""

    slot: int
    who: str = "ai"
    cmd: str = "?"
    personality: str = ""
    waves: dict[int, dict] = field(default_factory=dict)
    forms: dict[int, list[str]] = field(default_factory=dict)
    # wave -> (kind, name, cost) bought for that wave (RSLOG buy; sells have kind "sell")
    buys: dict[int, list[tuple[str, str, int]]] = field(default_factory=dict)

    def first_wave(self, pred) -> int | None:
        """First wave whose record satisfies pred, or None."""
        return next((w for w in sorted(self.waves) if pred(self.waves[w])), None)

@dataclass
class Match:
    """Everything parsed from one log."""

    path: Path
    seats: dict[int, Seat] = field(default_factory=dict)
    ticks: dict[str, list[tuple[int, int, int, int, int]]] = field(default_factory=lambda: {"Red": [], "Blue": []})
    winner: str | None = None
    end_wave: int | None = None
    time_limit: int | None = None          # seconds, 0 = off (None: an older log)
    # Final Battle rounds: round -> {"t", "red", "blue"} at spawn, then "result", "survivors", "t_end".
    final: dict[int, dict] = field(default_factory=dict)

    @property
    def players(self) -> list[Seat]:
        """Seats a human played."""
        return [s for s in self.seats.values() if s.who != "ai"]

def parse(path: Path) -> Match:
    """Parse one match log.

    Args:
        path: a log written by Zandronum's +logfile with rs_log on.

    Returns:
        The match record (seats, base health over time, winner).
    """
    m = Match(path)
    for line in path.read_text(errors="replace").splitlines():
        if (g := WAVE_RE.search(line)):
            wave, slot = int(g[1]), int(g[2])
            seat = m.seats.setdefault(slot, Seat(slot))
            seat.who, seat.cmd = g[3], g[4]
            seat.waves[wave] = {"gold": int(g[5]), "income": int(g[6]), "tier": int(g[7]),
                                "geysers": int(g[8]) + int(g[9]), "army": int(g[10])}
        elif (g := BUY_RE.search(line)):
            m.seats.setdefault(int(g[2]), Seat(int(g[2]))).buys.setdefault(int(g[1]), []).append((g[3], g[6].strip(), int(g[4])))
        elif (g := FORM_RE.search(line)):
            m.seats.setdefault(int(g[2]), Seat(int(g[2]))).forms[int(g[1])] = [u for u in g[3].split(",") if u]
        elif (g := TICK_RE.search(line)):
            m.ticks[g[2]].append((int(g[1]), int(g[3]), int(g[4]), int(g[5]), int(g[6])))
        elif (g := WIN_RE.search(line)):
            m.winner, m.end_wave = g[1], int(g[2])
        elif (g := AI_RE.search(line)):
            m.seats.setdefault(int(g[1]), Seat(int(g[1]))).personality = g[2]
        elif (g := FB_LIMIT_RE.search(line)):
            m.time_limit = int(g[1])
        elif (g := FB_SPAWN_RE.search(line)):
            m.final[int(g[1])] = {"t": int(g[2]), "red": int(g[3]), "blue": int(g[4])}
        elif (g := FB_RESULT_RE.search(line)):
            m.final.setdefault(int(g[1]), {}).update(result=g[3], survivors=int(g[4]), t_end=int(g[2]))
    return m

def seat_name(s: Seat) -> str:
    """Readable seat label."""
    who = "You" if s.who != "ai" else f"AI ({s.personality or '?'})"
    return f"{team_of(s.slot)} {s.slot % SLOTS_PER_TEAM + 1}: {who}, {s.cmd}"

def milestones(s: Seat) -> dict[str, int | None]:
    """Waves at which a seat reached tier 2, tier 3, its first and third geyser."""
    return {"tier2": s.first_wave(lambda r: r["tier"] >= 2), "tier3": s.first_wave(lambda r: r["tier"] >= 3),
            "gas1": s.first_wave(lambda r: r["geysers"] >= 1), "gas3": s.first_wave(lambda r: r["geysers"] >= 3)}

def buys_text(s: Seat, wave: int) -> str:
    """What a seat bought for one wave, grouped: units as "Imp x3" (sells as "-Imp"), the rest by name."""
    items = s.buys.get(wave, [])
    units = Counter(name for kind, name, _ in items if kind == "unit")
    sold = Counter(name for kind, name, _ in items if kind == "sell")
    parts = [f"{n} x{k}" if k > 1 else n for n, k in units.items()]
    parts += [f"-{n}" + (f" x{k}" if k > 1 else "") for n, k in sold.items()]
    parts += [name for kind, name, _ in items if kind not in ("unit", "sell")]
    return ", ".join(parts)

def opening(s: Seat, waves: int = OPENING_WAVES) -> str:
    """A seat's opening: its buys for waves 1..waves, one "W<n>: ..." group per wave."""
    return "; ".join(f"W{w}: {buys_text(s, w) or '-'}" for w in range(1, waves + 1))

def report(m: Match) -> str:
    """Markdown report for one match."""
    out = [f"# Match {m.path.stem}", ""]
    you = m.players
    result = "unfinished (no winner logged)"
    if m.winner:
        mine = {team_of(s.slot) for s in you}
        result = f"{m.winner} won at wave {m.end_wave}" + (" (you won)" if m.winner in mine else " (you lost)" if mine else "")
    out += [f"**Result:** {result}", ""]
    if m.time_limit is not None:
        limit = f"{m.time_limit // 60} min" if m.time_limit % 60 == 0 else f"{m.time_limit} s"
        out += [f"**Time limit:** {limit if m.time_limit else 'off'}"
                + ("" if m.final else (", no Final Battle" if m.time_limit else "")), ""]
    if m.final:
        out += ["## Final Battle", "", "| Round | At (s) | Red units | Blue units | Result | Survivors | Decided at (s) |",
                "|---|---|---|---|---|---|---|"]
        for n in sorted(m.final):
            r = m.final[n]
            out.append(f"| {n} | {r.get('t', '-')} | {r.get('red', '-')} | {r.get('blue', '-')} | {r.get('result', '-')} "
                       f"| {r.get('survivors', '-')} | {r.get('t_end', '-')} |")
        out.append("")
    out += ["| Seat | Tier 2 | Tier 3 | 1st geyser | 3rd geyser | Peak army | Last income/min |", "|---|---|---|---|---|---|---|"]
    for s in sorted(m.seats.values(), key=lambda s: s.slot):
        if not s.waves:
            continue
        ms = milestones(s)
        last = s.waves[max(s.waves)]
        out.append(f"| {seat_name(s)} | {ms['tier2'] or '-'} | {ms['tier3'] or '-'} | {ms['gas1'] or '-'} | {ms['gas3'] or '-'} "
                   f"| {max(r['army'] for r in s.waves.values())} | {last['income']} |")
    out += ["", "## Wave by wave", "", "| Wave | " + " | ".join(seat_name(s) for s in sorted(m.seats.values(), key=lambda s: s.slot) if s.waves) + " |",
            "|---|" + "---|" * sum(1 for s in m.seats.values() if s.waves)]
    waves = sorted({w for s in m.seats.values() for w in s.waves})
    for w in waves:
        cells = []
        for s in sorted(m.seats.values(), key=lambda s: s.slot):
            if not s.waves:
                continue
            r = s.waves.get(w)
            cells.append(f"T{r['tier']} G{r['geysers']} army {r['army']} gold {r['gold']}" if r else "")
        out.append(f"| {w} | " + " | ".join(cells) + " |")
    buyers = [s for s in sorted(m.seats.values(), key=lambda s: s.slot) if s.buys]
    if buyers:
        out += ["", "## Bought per wave", "", "What each seat bought before each wave (units, sells, upgrades, research, tiers, geysers).", "",
                "| Wave | " + " | ".join(seat_name(s) for s in buyers) + " |", "|---|" + "---|" * len(buyers)]
        for w in sorted({w for s in buyers for w in s.buys}):
            out.append(f"| {w} | " + " | ".join(buys_text(s, w) for s in buyers) + " |")
    out += ["", "## Army composition (last recorded wave)", ""]
    for s in sorted(m.seats.values(), key=lambda s: s.slot):
        if s.forms:
            c = Counter(s.forms[max(s.forms)])
            out.append(f"- **{seat_name(s)}:** " + ", ".join(f"{n} x{k}" for n, k in c.most_common()))
    out += ["", "## Bases over time (every 30 s)", "", "| t (s) | Red alive | Red bastion | Red CORE | Blue alive | Blue bastion | Blue CORE |",
            "|---|---|---|---|---|---|---|"]
    red = {t[0]: t for t in m.ticks["Red"]}
    blue = {t[0]: t for t in m.ticks["Blue"]}
    for sec in sorted(set(red) & set(blue)):
        if sec % 30 == 0:
            r, b = red[sec], blue[sec]
            out.append(f"| {sec} | {r[1]} | {r[3]} | {r[4]} | {b[1]} | {b[3]} | {b[4]} |")
    return "\n".join(out) + "\n"

def trends(directory: Path) -> str:
    """One table over every recorded match: your timings against the AI's."""
    rows = ["| Match | Result | You | Your tier 2 / 3 | AI tier 2 / 3 | Your 1st geyser | AI 1st geyser | Your peak army | AI peak army |",
            "|---|---|---|---|---|---|---|---|---|"]
    wins = games = 0
    for path in sorted(directory.glob("match-*.log")):
        m = parse(path)
        you = m.players
        if not you or not any(s.waves for s in you):
            continue
        me = you[0]
        ais = [s for s in m.seats.values() if s.who == "ai" and s.waves and team_of(s.slot) != team_of(me.slot)]
        mm = milestones(me)
        am = [milestones(a) for a in ais]
        def avg(key: str) -> str:
            vals = [x[key] for x in am if x[key]]
            return f"{sum(vals) / len(vals):.1f}" if vals else "-"
        result = "?" if not m.winner else ("won" if m.winner == team_of(me.slot) else "lost")
        games += m.winner is not None
        wins += result == "won"
        if m.final:
            result += " (Final Battle)"
        rows.append(f"| {path.stem} | {result} | {me.cmd} | {mm['tier2'] or '-'} / {mm['tier3'] or '-'} | {avg('tier2')} / {avg('tier3')} "
                    f"| {mm['gas1'] or '-'} | {avg('gas1')} | {max(r['army'] for r in me.waves.values())} "
                    f"| {max((max(r['army'] for r in a.waves.values()) for a in ais), default='-')} |")
    head = f"# Rift Strike: your matches ({wins} won of {games} finished)\n\n"
    return head + "\n".join(rows) + "\n\n" + openings(directory)

def openings(directory: Path) -> str:
    """Every recorded match's openings side by side (each side's buys for its first waves) and the outcome."""
    rows = [f"## Openings (buys before waves 1-{OPENING_WAVES})", "",
            "| Match | Winner | Red | Red opening | Blue | Blue opening |", "|---|---|---|---|---|---|"]
    for path in sorted(directory.glob("match-*.log")):
        m = parse(path)
        sides = {team: [s for s in m.seats.values() if team_of(s.slot) == team and s.buys] for team in ("Red", "Blue")}
        if not sides["Red"] and not sides["Blue"]:
            continue
        winner = f"{m.winner} (wave {m.end_wave})" if m.winner else "-"
        cells = []
        for team in ("Red", "Blue"):
            seats = sorted(sides[team], key=lambda s: s.slot)
            cells.append(" / ".join(f"{s.cmd} ({'you' if s.who != 'ai' else 'AI'})" for s in seats) or "-")
            cells.append(" / ".join(opening(s) for s in seats) or "-")
        rows.append(f"| {path.stem} | {winner} | " + " | ".join(cells) + " |")
    return "\n".join(rows) + "\n"

def main() -> int:
    """Entry point."""
    if len(sys.argv) >= 2 and sys.argv[1] == "--trends":
        directory = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__file__).resolve().parent.parent / "build" / "matches"
        text = trends(directory)
        (directory / "trends.md").write_text(text)
        print(text)
        return 0
    if len(sys.argv) != 2:
        print(__doc__.strip().splitlines()[2], file=sys.stderr)
        return 2
    path = Path(sys.argv[1])
    m = parse(path)
    text = report(m)
    out = path.with_suffix(".md")
    out.write_text(text)
    print(f"match-report: {out}")
    print(text.split("## Wave by wave")[0].rstrip())
    return 0

if __name__ == "__main__":
    sys.exit(main())
