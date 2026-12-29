"""Nothing phones home (invariant 12): where the code can connect to, and that a run does not.

docs/compliance/PRIVACY.md makes these statements to customers.
"""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from emissiongate.tools.exports import connect

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "emissiongate"
PRIVACY = (ROOT / "docs" / "compliance" / "PRIVACY.md").read_text(encoding="utf-8")

NETWORK = re.compile(
    r"aiohttp|asyncio|boto3|botocore|ftplib|http|httpx|paramiko|requests|smtplib|socket|"
    r"socketserver|ssl|telnetlib|urllib|urllib3|webbrowser|websockets|xmlrpc"
)
MAY_CONNECT = {
    "llm/factory.py",  # reads the address of the model's server, and checks it against the policy
    "llm/ollama.py",
    "llm/openai_compat.py",  # the same, for a company's own endpoint. It has no address of its own
    "tools/grid_uk.py",
    "tools/scm/fixes.py",  # the same address, by the class in github.py
    "tools/scm/azure.py",  # at the address that the job gives, as for GitLab
    "tools/scm/bitbucket.py",
    "tools/scm/github.py",
    "tools/scm/gitlab.py",
    "tools/scm/rest.py",  # what all do; it has no address of its own
}
ADDRESSES = {  # each has to be in PRIVACY.md
    "https://api.github.com": "tools/scm/github.py",
    "https://api.bitbucket.org/2.0": "tools/scm/bitbucket.py",
    "https://api.carbonintensity.org.uk": "tools/grid_uk.py",
    "http://localhost:11434": "config.py",
}
NOT_CONNECTED_TO = {
    "https://bitbucket.org": "the address of a comment, which a person may open",
    "https://dev.azure.com/ORGANISATION": "the help of an option, whose address the job gives",
    "https://carbonintensity.org.uk": "the attribution in the snapshot",
    "https://json-schema.org/draft/2020-12/schema": "which version of JSON Schema a file has",
    "https://raw.githubusercontent.com/MohdJaved01/emissiongate/main/src/emissiongate/data": (
        "where an editor finds the schema"
    ),
}


def _imports(tree: ast.AST) -> set[str]:
    names = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    names |= {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    return {n.split(".")[0] for n in names}


def test_only_these_files_can_connect_and_only_to_these_addresses() -> None:
    connects, found = set(), {}
    for path in sorted(SRC.rglob("*.py")):
        tree, name = ast.parse(path.read_text(encoding="utf-8")), path.relative_to(SRC).as_posix()
        if any(map(NETWORK.fullmatch, _imports(tree))):
            connects.add(name)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                for url in re.findall(r"https?://[A-Za-z][\w.:/-]*", node.value):
                    found[url.rstrip("/.")] = name
    assert connects == MAY_CONNECT
    assert {u: f for u, f in found.items() if u not in NOT_CONNECTED_TO} == ADDRESSES
    for address in ADDRESSES:
        assert address.split("/")[2] in PRIVACY


RUN = """
import dataclasses, json, sys
sys.modules["pyarrow"] = None  # not needed here, and some machines refuse to load it
tried = []
def watch(event, args):
    if event in ("socket.connect", "socket.sendto", "socket.sendmsg", "socket.getaddrinfo",
                 "socket.gethostbyname", "urllib.Request", "http.client.connect"):
        tried.append([event, repr(args)])
sys.addaudithook(watch)
from pathlib import Path
from emissiongate.config import load_settings
from emissiongate.orchestrator.gate import Gate, PlanFiles
from emissiongate.orchestrator.measure import Tracker
here = Path.cwd()
settings = dataclasses.replace(load_settings(here), cwd=here, runs_dir=here / "runs")
gate = Gate(settings, None, "b" * 40, "a" * 40, plans=PlanFiles(plan=Path(sys.argv[1]))).run()
tracker = Tracker("IND")
tracker.start()
measured = tracker.stop()
print(json.dumps({"tried": tried, "status": gate.result.status, "error": tracker.error,
                  "forced": tracker._tracker._force_cpu_power,
                  "g_per_kwh": measured and measured.g_per_kwh}))
"""

# What a repository, a home directory or a shell could hold. Nothing listens on port 9: it is the
# attempt that counts.
SETTINGS = {
    "output_methods": "csv,api",
    "output_dir": ".",
    "output_file": "written.csv",
    "live_output_file": "written-live.csv",
    "save_to_api": "true",
    "api_endpoint": "http://127.0.0.1:9",
    "api_key": "x",
    "emissions_endpoint": "http://127.0.0.1:9",  # gets the login name of the person as well
    "experiment_id": "00000000-0000-0000-0000-000000000000",
    "force_cpu_power": "1",
    "force_carbon_intensity_g_co2e_kwh": "1",
}


def test_a_run_connects_to_nothing_whatever_other_settings_say(tmp_path: Path) -> None:
    """CodeCarbon would send the machine's details and the login name to any address that a
    `.codecarbon.config` names, write any file, and take its power figure from there. A branch
    can bring it."""
    text = "[codecarbon]\n" + "".join(f"{k}={v}\n" for k, v in SETTINGS.items())
    (tmp_path / "home").mkdir()
    for place in (tmp_path, tmp_path / "home"):
        (place / ".codecarbon.config").write_text(text, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("EG_")}
    env |= {f"CODECARBON_{k.upper()}": v for k, v in SETTINGS.items()}
    env |= {"HOME": str(tmp_path / "home"), "USERPROFILE": str(tmp_path / "home")}
    plan = ROOT / "tests" / "fixtures" / "plans" / "terraform-1.9.8-trivy-checks.json"
    done = subprocess.run(
        [sys.executable, "-c", RUN, str(plan)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    out = json.loads(done.stdout.splitlines()[-1])
    assert out["tried"] == [] and out["error"] is None and out["status"]
    assert not list(tmp_path.rglob("written*"))
    assert out["forced"] is None and out["g_per_kwh"] > 100  # India's grid, not the 1 of above


def test_duckdb_never_loads_or_downloads_an_extension() -> None:
    """Its connections are made in C, where the test above cannot see them."""
    opened = [p for p in SRC.rglob("*.py") if "duckdb.connect(" in p.read_text(encoding="utf-8")]
    assert opened == [SRC / "tools" / "exports.py"]
    with connect() as con:
        for name in ("autoinstall_known_extensions", "autoload_known_extensions"):
            assert con.execute(f"select current_setting('{name}')").fetchone() == (False,)
