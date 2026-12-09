import pcbnew, sys
src, dst, dsn, layers = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
b = pcbnew.LoadBoard(src)
for t in list(b.GetTracks()): b.Remove(t)
if layers > 2: b.SetCopperLayerCount(layers)
pcbnew.SaveBoard(dst, b)
b = pcbnew.LoadBoard(dst)
ok = pcbnew.ExportSpecctraDSN(b, dsn)
print("dsn", ok, "nets", b.GetNetCount(), "layers", b.GetCopperLayerCount(), "pads", len(b.GetPads()))
