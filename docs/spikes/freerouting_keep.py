import pcbnew, sys, json
src, dst, dsn, net = sys.argv[1:5]
b = pcbnew.LoadBoard(src)
kept = []
for t in list(b.GetTracks()):
    if t.GetNetname() == net and t.GetClass() == "PCB_TRACK":
        t.SetLocked(True); kept.append([t.GetStart().x, t.GetStart().y, t.GetEnd().x, t.GetEnd().y, t.GetLayerName()])
    else: b.Remove(t)
pcbnew.SaveBoard(dst, b)
pcbnew.ExportSpecctraDSN(pcbnew.LoadBoard(dst), dsn)
json.dump(kept, open(dst + ".kept.json", "w"))
print("RESULT kept", len(kept), "of net", net)
