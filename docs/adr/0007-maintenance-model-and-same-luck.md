# 7. A service is an engine swap, and every policy faces the same luck

Date: 2026-12-14. Status: accepted.

## Context
C-MAPSS shows engines wearing out, not what happens after a repair. The project compares maintenance policies, so it needs a clear rule for what a service does. It also has to make sure that a policy doesn't win just because its engines happened to last longer.

## Decision
**A service swaps the engine.** A spare goes on the aircraft and starts a new life at cycle 1. The old engine goes to the shop, comes back as a spare after 10 days, and can fly on another aircraft. A swap holds one crew and one hangar slot the whole time: 4 days if it was planned, 10 days after a failure. Failed aircraft wait in line and get crews first.

**All luck is decided before day 1.** From one seed, `simulator/world.py` writes down every flight, every starting age, and for every aircraft the list of engines it will get, with their failure points. Every policy then runs in that same world. The second engine on an aircraft is the same one, whatever the policy does.

**One engine model per base.** Each base flies one fictional model, so every spare there fits every aircraft there.

## Consequences
- Differences between policies come from decisions, and can be compared seed by seed.
- Three separate IDs are needed: the aircraft, the physical engine, and one installed life of that engine.
- A policy only sees a `FleetView`, which holds no failure points.
- `docs/fleet-load-check.md` shows the assumed crews are a fair challenge: one crew per base is overloaded, two is tight, three is comfortable.
- One engine per aircraft is a simplification. Real airliners have at least two.
- All durations and capacities are assumptions, kept in `config/simulation.yaml`. Results only hold for a fleet that works this way.

## Alternatives
- **Reset the old engine's counter:** easier, but it would pretend that a repair makes an engine new, and it would mix up two lives of data.
- **New random numbers for every policy:** would need many more runs to tell a better policy from a lucky one.
