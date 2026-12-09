import pcbnew, sys, json
b = pcbnew.LoadBoard(sys.argv[1]); kept = json.load(open(sys.argv[2]))
now = {(t.GetStart().x, t.GetStart().y, t.GetEnd().x, t.GetEnd().y, t.GetLayerName()) for t in b.GetTracks() if t.GetClass() == "PCB_TRACK"}
now |= {(e[2], e[3], e[0], e[1], e[4]) for e in now}  # either direction
print("RESULT kept tracks still present:", sum(1 for k in kept if tuple(k) in now), "of", len(kept))
