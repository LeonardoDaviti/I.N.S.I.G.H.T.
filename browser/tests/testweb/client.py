"""Calls the browser service from inside the test network: client.py <service> <METHOD> <path> [json] [repeat]."""
import json
import sys
import urllib.request

service, method, path = sys.argv[1:4]
body = sys.argv[4] if len(sys.argv) > 4 else None
repeat = int(sys.argv[5]) if len(sys.argv) > 5 else 1
for _ in range(repeat):
    request = urllib.request.Request(f"http://{service}:8790{path}", method=method,
                                     data=body.encode() if body is not None else None,
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=300) as answer:
        out = json.load(answer)
    if repeat == 1:
        print(json.dumps(out))
    else:
        print(json.dumps({k: out.get(k) for k in ("state", "status", "requests", "actions")}))
