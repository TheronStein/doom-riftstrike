# Rift Strike

A team strategy mode for Doom on Zandronum. Each commander buys a formation once and sends it back into battle on successive waves. Up to three commanders on each side take turns deploying. Bots fill empty seats and decide whether to invest in income, research upgrades or buy a counter to the opposing army.

**[Theron Steinbrecher](https://theronstein.com)** · ACS game logic · Python tooling · TOML rules

## Follow one decision through the code

The first [build order](tools/build-orders.toml) tells a bot to buy eight units on its first wave and invest in a geyser on the second. Here’s how that purchase reaches the server.

1. [The plan compiler](tools/gen-ai-plans.py) resolves a unit name against the generated roster. Each instruction packs the wave, operation, argument and count into one integer. A typo fails the build with the order and wave that caused it.
2. [RS_AI_OrderTurn](src/acs/inc/rs_ai.acs#L144) decodes the instruction and looks for free formation cells. [RS_Buy](src/acs/inc/rs_economy.acs#L450) checks the unit, tier, placement and price before changing the board.
3. After the scripted opening, the bot follows one of [seven strategies](tools/ai-strategies.toml). [RS_AI_Scout](src/acs/inc/rs_ai.acs#L205) records enemy composition. [RS_AI_PickUnit](src/acs/inc/rs_ai.acs#L767) weighs available counters against the remaining budget.
4. [RS_Main](src/acs/riftstrike.acs#L327) schedules bot turns across game ticks and spawns the next formation from each team. [The match reporter](tools/match-report.py) turns structured events into a Markdown comparison of purchases, army sizes and income.

## Engineering constraints

| Problem | Implementation |
| --- | --- |
| ACC allows 128 map variables per library | [The table compiler](tools/gen-tables.py) packs per-unit fields into indexed rows. The current library uses 124 slots including the generated tables. [The linter](tools/lint-acs.py) detects overflow and case-insensitive naming collisions. |
| Reproducing a matchup with one tester | [Self-play controls](src/acs/inc/rs_selfplay.acs) let one player command both sides, pause the economy and advance a wave without resetting either formation. |
| A projectile can miss a moving target during its flight | [The aiming routine](src/acs/inc/rs_lob.acs#L70) samples movement during the wind-up and estimates where the target will be when the shell arrives. |
| Network traffic grows with army size | [The health display](src/acs/inc/rs_bar.acs) sends changes in health level and lets clients draw the bars locally. |

## Run the checks

From the repository root, use Python 3.11 or newer. The default checks use the standard library and temporary files. They require no game installation, downloads or network access.

```sh
python3 -I tests/check.py
```

The suite generates the rule and bot tables, checks the ACS include graph and variable budget, decodes the opening purchases, catches invalid input and verifies the report against synthetic events. The expected lint warning at 124 of 128 variables shows how close the module is to the compiler limit.

For the sixth check, install Zandronum ACC with its matching ACS headers, including `zcommon.acs`, and make `acc` available on your path.

```sh
python3 -I tests/check.py --acc
```

The compile check was verified with ACC 1.60 for Zandronum 3.2.1. It compiled 362 functions and 119 scripts. The temporary object is discarded after the test.

## Scope

This source snapshot includes the match coordinator and 24 ACS modules, [server settings](src/CVARINFO), [input bindings](src/KEYCONF), [rules](tools/units.toml) for 146 unit definitions, 17 commanders and 93 upgrades, and 21 scripted openings.

The full game also uses actor definitions, maps, sprites, audio and engine resources. Those resources and the playable package are outside this repository. For compilation, the standalone table generator substitutes neutral values for fields normally derived from engine actors, including inherited health and attack classifications. The checks cover script compilation and the data pipeline. Gameplay and balance require the complete runtime.
