import os
import requests

base = "http://standby-check:8080"
headers = {"X-API-Key": os.environ["BANKROTAI_API_KEY"]}
r = requests.get(base+"/health/ready", timeout=10)
print("outage",r.status_code,r.headers.get("X-BankrotAI-Mode"))
assert r.status_code == 200 and r.headers.get("X-BankrotAI-Mode") == "standby"
assert requests.get(base+"/api/lots",headers=headers,timeout=8).status_code == 401
assert requests.post(base+"/api/sync/lots",headers=headers,timeout=8).status_code == 503
r = requests.post(base+"/api/auth/login",json={"username":"snapshot-test","password":os.environ["TEST_PASSWORD"]}, headers=headers,timeout=10)
print("login",r.status_code)
assert r.ok
headers["Cookie"] = "bankrotai_session="+r.cookies["bankrotai_session"]

def read(path):
    r = requests.get(base+path,headers=headers,timeout=18)
    print(path,r.status_code,len(r.content))
    r.raise_for_status()
    return r.json()

read("/api/auth/me")
read("/api/regions")
read("/api/stats?city_slug=yaroslavl")
lots = read("/api/lots?city_slug=yaroslavl&page=1&per_page=2")
print("lots",lots.get("total"))
read("/api/lots/"+str(lots["items"][0]["id"])+"?city_slug=yaroslavl")
dataset = read("/api/map/datasets/current")
print("points",dataset["point_count"])
assert dataset["point_count"]>0
read("/api/map/tiles/"+dataset["version"]+"/7/78/38")
