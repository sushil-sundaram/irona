import pcbnew, sys
src, ses, dst = sys.argv[1:4]
b = pcbnew.LoadBoard(src)
ok = pcbnew.ImportSpecctraSES(b, ses)
pcbnew.ZONE_FILLER(b).Fill(b.Zones())
pcbnew.SaveBoard(dst, b)
tr = [t for t in b.GetTracks() if t.GetClass() == "PCB_TRACK"]; vi = [t for t in b.GetTracks() if t.GetClass() == "PCB_VIA"]
print("RESULT import", ok, "tracks", len(tr), "vias", len(vi), "layers", sorted({t.GetLayerName() for t in tr}))
