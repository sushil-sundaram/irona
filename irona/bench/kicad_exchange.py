"""Runs inside KiCad's Python.

    kicad_exchange.py strip  BOARD BARE DSN   # copy without tracks and vias, and its Freerouting input
    kicad_exchange.py import BARE SES OUT     # put a Freerouting session's copper on the bare board
"""

import sys

import pcbnew


def strip(board_path, bare_path, dsn_path):
    board = pcbnew.LoadBoard(board_path)
    for item in list(board.GetTracks()):
        board.RemoveNative(item)
    pcbnew.SaveBoard(bare_path, board)
    if not pcbnew.ExportSpecctraDSN(pcbnew.LoadBoard(bare_path), dsn_path):
        raise SystemExit("KiCad could not export the board for Freerouting")


def import_session(bare_path, ses_path, out_path):
    board = pcbnew.LoadBoard(bare_path)
    if not pcbnew.ImportSpecctraSES(board, ses_path):
        raise SystemExit("KiCad could not import the Freerouting session file")
    pcbnew.SaveBoard(out_path, board)


if __name__ == "__main__":
    {"strip": strip, "import": import_session}[sys.argv[1]](*sys.argv[2:5])
