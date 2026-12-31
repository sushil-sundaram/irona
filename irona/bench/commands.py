"""`irona bench score` and `irona bench run`."""

import json
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from irona.bench import corpus, run, score
from irona.contract import MissingInput


def cmd_score(args) -> int:
    """Score one routed board against the same board with its copper removed."""
    before = args.open_before
    if before is None:
        bare = Path(args.bare)
        before = score.drc_counts(bare)["unconnected"]
    print(json.dumps(score.score(Path(args.board), before)))
    return 0


def cmd_run(args) -> int:
    """Route a tier or family of the benchmark, writing results after every board."""
    boards = corpus.load(args.corpus, args.tier, args.family)
    if args.names:
        boards = [b for b in boards if b.folder.name in args.names or b.name in args.names]
    if args.limit:
        boards = boards[:args.limit]
    if not boards:
        raise MissingInput("no board matches that tier, family and name")
    results, failed = [], []
    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:  # the work is in subprocesses
        pending = {pool.submit(run.route_board, e, args.jar, args.runs, args.timeout, args.keep, args.ground_vias): e for e in boards}
        for i, done in enumerate(as_completed(pending), 1):
            entry = pending[done]
            try:
                line = done.result()
                results.append(line)
                said = f"clean={line['clean']} routability={line['routability']} drv={line['drv']}"
            except MissingInput:
                pool.shutdown(cancel_futures=True)
                raise
            except Exception as exc:  # one bad board must not end a long run
                failed.append({"board": entry.folder.name, "error": str(exc)})
                said = str(exc)
            print(f"[{i}/{len(boards)}] {entry.folder.name}: {said}", file=sys.stderr, flush=True)
            results.sort(key=lambda r: r["board"])
            score.dump({"summary": score.summary(results), "boards": results, "failed": failed}, args.out)
    print(json.dumps({**score.summary(results), "failed": len(failed)}))
    return 0


def main(args) -> int:
    try:
        return {"score": cmd_score, "run": cmd_run}[args.bench_command](args)
    except MissingInput as exc:
        print(str(exc), file=sys.stderr)
        return 10
