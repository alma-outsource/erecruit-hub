"""Command line.

  python -m erecruit_hub serve [--port 8765]          start the web app
  python -m erecruit_hub tools                         list tools
  python -m erecruit_hub run load-contacts FILE [--entity crewforce] [--live] [--set source_id=331 ...]

The CLI runs the exact same code as the web app; results land in var/jobs/<id>/ and show up
in the web app's job history.

Layer: top (same level as main.py). Heavy imports happen inside main() so ``--help`` and ``serve``
start quickly.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path


def main(argv=None) -> int:
    """Parse ``argv`` and run the command. Returns the process exit code (0 = success)."""
    ap = argparse.ArgumentParser(prog="erecruit_hub")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="start the web app")
    # Local only by default: the app has no login. Only change --host if you add auth first.
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--reload", action="store_true")
    sub.add_parser("tools", help="list tools")
    r = sub.add_parser("run", help="run a tool once")
    r.add_argument("tool")
    r.add_argument("file")
    r.add_argument("--environment", default="production", choices=["production", "test"])
    r.add_argument("--entity", default="outsource", choices=["outsource", "crewforce"])
    r.add_argument("--live", action="store_true", help="make changes (default is a dry run)")
    r.add_argument("--yes", action="store_true", help="don't ask before a live run")
    r.add_argument("--set", action="append", default=[], metavar="KEY=VALUE",
                   help="tool option, e.g. --set source_id=331 --set precheck=false")
    a = ap.parse_args(argv)

    if a.cmd == "serve":
        import uvicorn
        print(f"Erecruit Hub on http://{a.host}:{a.port}")
        uvicorn.run("erecruit_hub.main:app", host=a.host, port=a.port, reload=a.reload)
        return 0

    from .tools import TOOLS
    if a.cmd == "tools":
        for t in TOOLS.values():
            print(f"{t.name:<24} {'WRITES' if t.writes else 'read-only':<9} {t.title}")
        return 0

    tool = TOOLS.get(a.tool)
    if not tool:
        print(f"Unknown tool {a.tool}. Try: {', '.join(TOOLS)}")
        return 2
    params: dict = {"environment": a.environment, "entity": a.entity, "dry_run": not a.live}
    # --set values are parsed as JSON when possible (numbers, true/false, lists), otherwise kept as text.
    for kv in a.set:
        k, _, v = kv.partition("=")
        try:
            params[k] = json.loads(v)
        except json.JSONDecodeError:
            params[k] = v
    # Same rule as the web API: a live run of a writing tool must be confirmed by typing LIVE
    # (or --yes for scripted use) before confirm_live is set.
    if a.live and tool.writes:
        if not a.yes:
            ans = input(f"LIVE run of {tool.title} on {a.entity} {a.environment}. Type LIVE to continue: ")
            if ans.strip() != "LIVE":
                print("Aborted.")
                return 1
        params["confirm_live"] = True
    from .jobs import manager
    # Work on a copy so the tool never touches the user's original file.
    src = Path(a.file)
    tmp = Path(tempfile.mkdtemp()) / src.name
    shutil.copy2(src, tmp)
    params["_input"] = str(tmp)
    job = manager().run_sync(tool.name, tool.title, params, tool.run)
    for name in job.artifacts:
        print(f"  file: {job.dir / name}")
    print(f"Status: {job.status}  {json.dumps(job.summary, default=str)}")
    return 0 if job.status == "succeeded" else 1


if __name__ == "__main__":
    sys.exit(main())
