"""Exercise the reversible installer against a fake firewall, never the host."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.skipif(sys.platform == "win32", reason="Linux production shell")
def test_https_mss_start_stop_is_idempotent_and_preserves_unrelated_rules(tmp_path):
    binary = tmp_path / "iptables"
    binary.write_text('''#!/usr/bin/env python3
import json,os,sys
from pathlib import Path
p=Path(os.environ['FAKE_FIREWALL_STATE'])
s=json.loads(p.read_text())
op=sys.argv[1]
if op=='-C':sys.exit(0 if s['installed'] else 1)
s['operations'].append(sys.argv[1:])
s['installed']=op=='-I'
p.write_text(json.dumps(s))
''')
    binary.chmod(0o755)
    state = tmp_path / "firewall.json"
    state.write_text(json.dumps(dict(installed=False, unrelated=["original-rule"], operations=[])))
    env = {**os.environ, "PATH": str(tmp_path)+os.pathsep+os.environ["PATH"], "FAKE_FIREWALL_STATE": str(state)}
    script = Path(__file__).resolve().parents[1] / "scripts/regru-web-tcp-mss.sh"
    for action in ("start", "start", "stop", "stop"):
        subprocess.run(["bash", str(script), action], env=env, check=True, capture_output=True)
    result = json.loads(state.read_text())
    assert result["unrelated"] == ["original-rule"] and result["installed"] is False
    assert [op[0] for op in result["operations"]] == ["-I", "-D"]
    installed = result["operations"][0]
    assert installed[installed.index("--dport")+1] == "443"
    assert installed[installed.index("--set-mss")+1] == "1200"


@pytest.mark.skipif(sys.platform == "win32", reason="Linux production shell")
def test_https_mss_install_failure_is_not_reported_as_success(tmp_path):
    binary = tmp_path / "iptables"
    binary.write_text("#!/usr/bin/env bash\nif [[ $1 == -C ]]; then exit 1; fi\nexit 7\n")
    binary.chmod(0o755)
    env = {**os.environ, "PATH": str(tmp_path)+os.pathsep+os.environ["PATH"]}
    script = Path(__file__).resolve().parents[1] / "scripts/regru-web-tcp-mss.sh"
    result = subprocess.run(["bash", str(script), "start"], env=env, capture_output=True)
    assert result.returncode == 7
