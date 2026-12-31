"""Runs inside KiCad's Python.

    kicad_exchange.py strip  BOARD BARE DSN   # copy without tracks and vias, and its Freerouting input
    kicad_exchange.py import BARE SES OUT [fill]   # put a Freerouting session's copper on the bare board
"""

import sys

import pcbnew


def unique_references(footprints):
    """KiCad will not export a board with two footprints of one reference (logos are often all "G***")."""
    taken = {f.GetReference() for f in footprints}
    seen = set()
    for f in footprints:
        ref = f.GetReference()
        if not ref or ref in seen:
            base, n, ref = ref, 2, "X"
            while base and (not ref or ref == "X" or ref in taken):
                ref, n = f"{base}_{n}", n + 1
            while ref in taken:
                ref, n = f"X{n}", n + 1
            f.SetReference(ref)
            taken.add(ref)
        seen.add(ref)


def strip(board_path, bare_path, dsn_path):
    board = pcbnew.LoadBoard(board_path)
    for item in list(board.GetTracks()):
        board.RemoveNative(item)
    unique_references(list(board.GetFootprints()))
    pcbnew.SaveBoard(bare_path, board)
    if not pcbnew.ExportSpecctraDSN(pcbnew.LoadBoard(bare_path), dsn_path):
        raise SystemExit("KiCad could not export the board for Freerouting")


def import_session(bare_path, ses_path, out_path, fill=""):
    board = pcbnew.LoadBoard(bare_path)
    if not pcbnew.ImportSpecctraSES(board, ses_path):
        raise SystemExit("KiCad could not import the Freerouting session file")
    if fill:
        pcbnew.ZONE_FILLER(board).Fill(board.Zones())
    pcbnew.SaveBoard(out_path, board)


if __name__ == "__main__":
    {"strip": strip, "import": import_session}[sys.argv[1]](*sys.argv[2:])
