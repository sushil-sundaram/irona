# KiCad plugin (plan §9): one Irona plugin with preview and Accept

## Intent

Use Irona's checks, placement and critical routing from inside the PCB editor: see what would change, then accept it.

## Goals, non-goals

*   One `plugins/irona/` replaces the four folders. Nothing you have today is lost.
*   Preview first; nothing changes until Accept.
*   Not now: KiCad's newer IPC interface (only partly tested), full autorouting (needs Java, which KiCad's sandbox
    does not have), changes to the engines.

## Approaches

1.  **View-only.** Draws the proposal; you apply it from the command line. Smallest.
2.  **With Accept** (picked). Applies the proposal from the plugin.

## Behaviour

*   **One window, tabs:** Checks, Place, Route critical, Simulator, Review, Docs. Checks lists the DRC/ERC
    findings. The last three keep today's dialogs.
*   **Preview** works from the saved files, so it asks you to save first when the board has unsaved changes. It
    draws on `User.9` (the comments layer where the board has `User.9` switched off): an outline and reference for each moved part, or the proposed tracks and vias. "Clear
    preview" removes only what Irona drew.
*   **Accept** changes the board that is open in KiCad, not the file, so you look at it and save it yourself. It
    refuses if the board changed since the preview.
    *   *Placement:* moves the parts, and writes their positions to an `[accepted]` table in `placement.toml` (the rest
        of the file is kept, with a backup). Rerunning `irona place` then gives the same board. Those parts stay
        put until you delete that table. (Changed in review from `fixed` entries, which would block placing once a part
        was removed.)
    *   *Critical routes:* adds exactly the previewed tracks and vias, locked. Nothing is rerouted.
*   **Refusals** are the ones the commands already make (a board with tracks, parts missing from the board, no
    `circuit.json`, routers not installed), shown as findings.
*   **Docs from KiCad:** with no Docker or KiBot in the sandbox, say that KiBot outputs need `irona docs` in a
    terminal, instead of suggesting a download.
*   **Installer:** installs `irona` and removes the four old folders.

**A change from the plan:** it said Accept reruns placement, which writes the board file while KiCad holds the old
copy; saving in KiCad would then undo it. Moving the parts in the open board avoids that.

## Testing

Preview data, the `placement.toml` edit, the refusals and the installer get automated tests; board changes are
tested with KiCad's Python without a window. The window itself and undo need a check by hand in KiCad.

## Left to the builder

Layout, wording, module split.
