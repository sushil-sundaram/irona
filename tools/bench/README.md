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

## Where this differs from the paper

- DRC and SES import use stock KiCad 9 instead of the paper's patched engine.
- The best of five runs is picked by clean pass, routability, errors, vias and length. The paper picks by potential
  gain, which is not computed here yet.
- KiCad's dangling-track, dangling-via and net-conflict warnings count as violations, as the paper's Table 13 says.
  `clean_errors_only` in the results leaves them out.
- Routing only: placement, current, heat and voltage drop are not scored.
