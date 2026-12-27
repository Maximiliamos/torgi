from pathlib import Path
import json
import os
import subprocess as sp
import sys
import shutil
import uuid

D = Path(__file__).resolve().parent
ssh = ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=15",
       "-o", "ServerAliveInterval=20", "-i", str(Path.home()/".ssh/bankrotai_regru_ed25519"), "root@37.140.195.69"]
base = "/opt/bankrotai/standby"
def remote(cmd, **kw):
    sp.run(ssh + ["set -eu; umask 077; mkdir -p "+base+"; cd "+base+"; "+cmd], check=True, **kw)

def pipe(cmd, target, **kw):
    with sp.Popen(cmd, stdout=sp.PIPE, **kw) as proc:
        try:
            remote(target, stdin=proc.stdout)
        finally:
            proc.stdout.close()
        if proc.wait():
            raise RuntimeError("source export failed")

def sync():
    if not shutil.which("docker"):
        raise RuntimeError("Docker CLI not installed")
    info = json.loads(sp.check_output(["docker","inspect","bankrotai-home-secondary"]))[0]
    if info["State"]["Health"]["Status"] != "healthy":
        raise RuntimeError("Home API not healthy")
    env = dict(v.split("=",1) for v in info["Config"]["Env"])
    version = info["Config"]["Image"].split(":")[-1]
    if len(version) != 40 or not version.isalnum():
        raise ValueError("Invalid home version")
    if "--image" in sys.argv:
        pipe(["docker","image","save","bankrotai-standby:1"],"docker load")
    tag = uuid.uuid4().hex
    name = "snapshot-"+tag
    try:
        sp.run(["docker","run","-d","--no-healthcheck","--name",name,"--network","bankrotai-home",
                "--memory=900m","-e","DATABASE_URL",info["Image"],"sleep","2400"],
               env=dict(os.environ,DATABASE_URL=env["DATABASE_URL"]),check=True,stdin=sp.DEVNULL,timeout=120)
        sp.run(["docker","exec","-i",name,"python","-"],input=(D/"snapshot.py").read_bytes(),check=True)
        remote("test $(df -Pk . | tail -1 | awk '{print $4}') -gt 1800000 && mkdir "+tag)
        pipe(["docker","exec",name,"gzip","-1c","/tmp/active.db"],"gzip -dc > "+tag+"/active.db")
        config = "".join(k+"="+env[k]+"\n" for k in ("BANKROTAI_API_KEY","AUTH_SESSION_SECRET"))
        remote("cat > "+tag+"/api.env",input=(config+"BANKROTAI_DEPLOY_SHA="+version+"\n").encode())
        remote("bash -s -- "+tag,input=(D/"activate.sh").read_text().encode())
    finally:
        sp.run(["docker","rm","-f",name],check=False)

if __name__=="__main__":
    import datetime
    import traceback
    with (D/"latest.log").open("a",encoding="utf8") as log:
        print(datetime.datetime.now().isoformat(),file=log,flush=True)
        try:
            for fd in (1, 2):
                os.dup2(log.fileno(),fd)
            sync()
        except Exception:
            traceback.print_exc(file=log)
            raise
        print("OK",datetime.datetime.now().isoformat(),file=log)
