"""Optional desktop client for the Pi's enrolled development-study protocol."""
import gzip
import hashlib
import json
import math
from pathlib import Path
import socket
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

def server():
    from ipaddress import IPv4Address, IPv4Network
    import os
    address = IPv4Address(os.environ["GHOST_EDGE_HOST"])
    if address not in IPv4Network((0x64400000,10)):
        raise ValueError("GHOST_EDGE_HOST must be the Core's private Tailnet address")
    return f"http://{address}:8767/api/edge/v1/"
POLICY = "intelligence-residual-v1"


def fit(rows, definition):
    selected = definition["indices"]
    penalty = definition["ridge"]
    matrix = [[r[i] for i in selected] for r in rows]
    width = len(selected)
    factor = [[0.0]*width for _ in selected]
    target = [r[-1] for r in rows]
    rhs = [math.fsum(r[i]*y for r,y in zip(matrix,target,strict=True))/len(rows) for i in range(width)]
    for i in range(width):
        for j in range(i+1):
            value = math.fsum(r[i]*r[j] for r in matrix)/len(rows)
            value -= math.fsum(factor[i][k]*factor[j][k] for k in range(j))
            factor[i][j] = math.sqrt(value+penalty) if i==j else value/factor[j][j]
    y = []
    for i in range(width):
        y.append((rhs[i]-math.fsum(factor[i][j]*y[j] for j in range(i)))/factor[i][i])
    result = [0.0]*width
    for i in reversed(range(width)):
        result[i] = (y[i]-math.fsum(factor[j][i]*result[j] for j in range(i+1,width)))/factor[i][i]
    return result


def cycle(token, version):
    def exchange(endpoint, payload=None, lease=None):
        headers = {"Authorization":"Bearer "+token}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        if lease:
            headers["X-Edge-Lease"] = lease
        request = Request(server()+endpoint, json.dumps(payload).encode() if payload is not None else None, headers)
        with urlopen(request, timeout=15) as response:
            data = response.read(1_000_001)
        if len(data)>1_000_000:
            raise ValueError("Unexpected response length")
        return gzip.decompress(data) if lease else json.loads(data)

    offer = exchange("poll", {"version":version,"tier":1,"device":socket.gethostname(),
                              "intelligence_protocol":POLICY,"accelerators":"Desktop CPU"})
    if not offer.get("job"):
        return False
    raw = exchange("dataset/"+offer["job"], lease=offer["lease"])
    if hashlib.sha256(raw).hexdigest()!=offer["sha256"] or len(raw)>768*1024:
        raise ValueError("Invalid study manifest")
    spec = json.loads(raw)
    model = spec["model"]
    if model["protocol"]!=POLICY or model["worker_class"]!="desktop" or spec["dataset"]!=offer["dataset"]:
        raise ValueError("Unexpected desktop study")
    start = time.perf_counter_ns()
    solutions = {name:fit(spec["rows"],definition) for name,definition in model["families"].items()}
    elapsed = time.perf_counter_ns()-start
    response = exchange("result", {"job":offer["job"],"lease":offer["lease"],"dataset":offer["dataset"],
                                  "version":version,"sha256":offer["sha256"],"solutions":solutions,
                                  "steps":len(solutions),"inferences":0,"backend":"Desktop CPU",
                                  "duration_ms":max(1,elapsed//1_000_000),"compute_ns":elapsed})
    receipt = response.get("receipt", {})
    if receipt.get("validation")!="PI_INTELLIGENCE_CERTIFIED":
        raise ValueError("Missing Pi numerical certificate")
    print(receipt["validation"],receipt["source_model"],receipt["domain"],elapsed,flush=True)
    return True


if __name__=="__main__":
    import sys
    token = Path(sys.argv[1]).read_text().strip()
    if len(token)!=64:
        raise ValueError("Missing desktop enrollment")
    while True:
        try:
            wait = 1 if cycle(token,sys.argv[2]) else 30
        except (HTTPError, URLError, OSError, ValueError, KeyError) as exc:
            print("Pi exchange deferred:",type(exc).__name__,getattr(exc,"code",""),flush=True)
            wait = 30
        time.sleep(wait)
