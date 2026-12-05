import fcntl
import json
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path

root = Path(__file__).resolve().parent
container = 'web2api-v12-start-lab'

def show(output, logs):
    rows = [json.loads(s) for s in output.splitlines() if s.startswith('{')]
    api = next((r for r in rows if 'correct' in r), {})
    clock = next((r for r in rows if 'client_epoch' in r), {})
    limits = [r for r in rows if 'restricted_status' in r]
    for r in limits:
        print(f"Web HTTP {r['restricted_status']} ({r['method']} {r['resource_type']}), Retry-After: {r.get('retry_after')}")
    if not api or not clock:
        print("No complete timing sample.")
        return False
    start = clock['client_epoch']
    events = [int(x)/1e9 for x in re.findall(r'LAB_WEB_INGRESS (\d+)',logs)]
    matched = [x for x in events if start-.001 <= x <= start+api['api_headers_s']+.002]
    if len(matched)!=1:
        print("Could not uniquely match API ingress.")
        return False
    ingress = matched[0]
    web = clock['web_epoch_ms']
    ok = api['correct'] and api['done'] and api['finish']=='stop'
    first = api['api_first_content_s']
    web_ms = web-ingress*1000 if web is not None else None
    print("API ingress -> first web text:", f"{web_ms:.0f} ms" if web_ms is not None else "unobserved")
    print("API ingress -> first API text:", f"{(start+first-ingress)*1000:.0f} ms" if first is not None else "unobserved")
    print("Correct complete answer:", ok)
    print("Benchmark:", "restricted sample" if limits else "valid" if ok and web_ms is not None else "incomplete")
    return ok and web_ms is not None and not limits

if __name__ == '__main__':
    with (root/'.speed-once.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit("A speed test is already running.")
        since = str(int(time.time())-1)
        with (root/'v12-start/measure.py').open() as probe:
            proc = subprocess.run(['docker','exec','-i',container,'python','-',str(10000+secrets.randbelow(890000))],stdin=probe,capture_output=True,text=True,timeout=125)
        result = subprocess.run(['docker','logs','--since',since,container],capture_output=True,text=True)
        valid = show(proc.stdout,result.stdout+result.stderr)
        if proc.returncode and not proc.stdout.strip():
            print("Probe failed:",proc.stderr.strip().splitlines()[-1:] or "no detail")
        sys.exit(0 if valid and not proc.returncode else 1)