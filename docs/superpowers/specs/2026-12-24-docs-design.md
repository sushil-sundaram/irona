# Documentation (plan §8): one small KiBot configuration behind `irona docs`

## Intent

`irona docs` should produce a complete set of outputs for any project, and a failing KiBot run should be seen.
Today `config/kibot.yaml` fails at once in CI ("Unknown import entry" in the latest run) and the step is allowed to
fail, so it shows as passed.

## Goals, non-goals

*   One configuration that works on any KiCad project, run by `irona docs` itself.
*   One set of each output, so it is clear which files go to the fab.
*   Today's outputs keep working on machines without Docker or KiBot.
*   Not now: KDT's fabrication and assembly drawings, preparing projects for templates.

## Approaches

1.  **Own small configuration** (picked). Works on any project; no drawing sheets.
2.  **Full KDT setup.** Professional drawings, but every project must be prepared to suit it; untested on KiCad 10.
3.  **Both.** Two configurations to maintain.

## Behaviour

*   **Who makes what.** kicad-cli keeps making Gerbers, drill files, placement, schematic PDF and the fab zip, as
    today. KiBot adds only what Irona cannot make: interactive BOM, 3D renders (top, bottom) and the STEP model,
    into `irona-out/docs/kibot/`.
*   **Configuration.** Moves to `irona/kibot.yaml` (shipped with the package). The broken import, the two old
    `global` keys, the DRC filter, the duplicate "engineering report" and the text report called KDT are removed.
*   **Running KiBot.** A `kibot` on PATH is used (as in CI). Otherwise Docker or Podman with the image pinned by
    digest (`ghcr.io/inti-cmnb/kicad10_auto_full@sha256:96e75f885b15617c6b38aef11db7856a93f4367cab7a0b6c2b30465557619330`).
    Irona never pulls the image itself (5.4 GB): if it is missing, the output is listed as skipped with the pull
    command. The container gets no network and works on a scratch copy of the project.
*   **Design notes.** `design_notes.md`: the sheet notes from `circuit.json`, and a summary of fresh `sim` results.
*   **Failures.** A KiBot run that fails is listed under `failed` with its last error. `irona docs --check` then
    exits 1.
*   **CI.** The docs job uses the pinned image and runs `irona docs --check`. The separate KiBot step and its
    `continue-on-error` go.
*   **Recorded output list.** The files of the first good run are listed in the README.

## Testing

Choosing how to run KiBot, the skip and failure paths and the design notes are tested with a stand-in for the
runner. An end-to-end run on the sample is done only where KiBot or the image is present.

## Left to the builder

The KiBot output type names (checked against the image while building), module layout and wording.
