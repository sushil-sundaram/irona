# Benchmark: routing scored the PCBWorld way

Measures follow [PCBWorld, arXiv 2607.05915v6](https://arxiv.org/pdf/2607.05915v6): clean pass (all connected, no
DRC error), routability, violations, wirelength and vias, as KiCad 9 judges them.

```bash
tools/bench/prepare.sh ~/irona-bench                      # build the boards once (Docker, about 4 GB)
curl -L -o ~/irona-bench/freerouting-2.1.0.jar \
  https://github.com/freerouting/freerouting/releases/download/v2.1.0/freerouting-2.1.0.jar
docker run --rm --user root -v "$PWD:/irona:ro" -v ~/irona-bench:/w -w /irona -e PYTHONDONTWRITEBYTECODE=1 \
  irona-bench python3 -m irona bench run /w/data/pcbench/exacad_sorted \
  --tier A --jar /w/freerouting-2.1.0.jar --out /w/tier-a.json
```

`--family motor|power|mcu` picks boards by folder name, a first guess that has not been checked against the schematics.

## Current KiCad boards

[pcb-corpus](https://github.com/punkfab/pcb-corpus) holds 235 boards from open hardware projects, each with its own
rules and an unrouted copy. Clone it and give the folder to `bench run`. Zones are refilled after routing, and
`clean_errors_only` is the measure that matches the corpus's own "clean". `--family` uses its `features.json`: motor
power, switching regulator, or STM32 and ESP32. Each board keeps its source project's licence, so none are copied here.

First run (2026-12-31): the 63 two- and four-layer motor, step-down, STM32 and ESP32 boards, one Freerouting 2.1.0
run each, 600 s limit, three at a time on 4 cores. 62 ran (1 failed on session import): 36 hit the time limit, and
the 26 that finished connected 91% on average, 1 of them clean. Of the connections left open on those 26, 191 of 268
were ground. On the 10 boards at least 95% routed, the router used 192 vias where the designers used 771. Treat
timeouts as "too slow here", not as unroutable.

`--ground-vias` gives each surface pad of a poured net a locked via before routing, where a pour on another layer
is there to meet it. On the ten boards that were at least 95% routed above (one run each): nine finished with 7 open
connections instead of 26 and 1 clean as before; the tenth, which had finished in 277 s, hit the 600 s limit. It is
off by default.

## Where this differs from the paper

- DRC and SES import use stock KiCad 9 instead of the paper's patched engine.
- The best of five runs is picked by clean pass, routability, errors, vias and length. The paper picks by potential
  gain, which is not computed here yet.
- KiCad's dangling-track, dangling-via and net-conflict warnings count as violations, as the paper's Table 13 says.
  `clean_errors_only` in the results leaves them out.
- Routing only: placement, current, heat and voltage drop are not scored.
