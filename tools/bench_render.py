"""Time one real 1080x1920 render on an already-processed project."""
import json, os, subprocess, sys, threading, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJECT = "p20261030062336-662805"
CLIP = sys.argv[1] if len(sys.argv) > 1 else "c001"

proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "engine", "engine.py"),
                         "--data-root", ROOT],
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL, text=True, bufsize=1)
res, cv = {}, threading.Condition()

def read():
    for line in proc.stdout:
        try: m = json.loads(line)
        except Exception: continue
        if "event" in m: continue
        with cv:
            res[str(m.get("id"))] = m
            cv.notify_all()

threading.Thread(target=read, daemon=True).start()

def call(method, params=None, timeout=1800):
    rid = f"r-{time.monotonic_ns()}"
    proc.stdin.write(json.dumps({"v":1,"id":rid,"method":method,"params":params or {}})+"\n")
    proc.stdin.flush()
    end = time.monotonic()+timeout
    with cv:
        while rid not in res:
            left = end-time.monotonic()
            if left <= 0: raise TimeoutError(method)
            cv.wait(left)
        return res.pop(rid)

t0 = time.monotonic(); call("ping"); print(f"engine start: {time.monotonic()-t0:.2f} s")
t0 = time.monotonic()
job = call("render.start", {"project_id": PROJECT, "clip_id": CLIP})["result"]["job"]
print(f"job accepted: {time.monotonic()-t0:.2f} s  id={job['id']}")
while True:
    st = call("jobs.get", {"id": job["id"]})["result"]["job"]
    print("  ", st.get("status"), st.get("progress_pct"),
          (st.get("message") or "")[:70])
    if st.get("status") in ("completed", "failed", "cancelled"):
        break
    if time.monotonic() - t0 > 1200:
        raise TimeoutError("render exceeded 20 minutes")
    time.sleep(1.0)
elapsed = time.monotonic()-t0
print(f"render {CLIP}: {elapsed:.1f} s  status={st.get('status')}")
print("engine work_s:", st.get("work_s"), "speed_x:", st.get("speed_x"))
rs = call("renders.list", {"project_id": PROJECT})["result"].get("renders") or []
if rs:
    r = rs[-1]
    print("render file:", r.get("path"))
    p = call("media.probe", {"path": r.get("path")})["result"]
    print("probe:", json.dumps(p)[:300])
proc.kill()
