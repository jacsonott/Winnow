"""Throwaway: does turning TcpPortRandomizationWin off stop ERR_NO_BUFFER_SPACE?"""
import collections, http.server, sys, threading, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))
from chromium_args import LAUNCH_ARGS
from playwright.sync_api import sync_playwright

ROUNDS, SECONDS = int(sys.argv[1]), int(sys.argv[2])

class H(http.server.BaseHTTPRequestHandler):      # HTTP/1.0: a connection per request
    def do_GET(self):
        self.send_response(200); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"ok")
    def log_message(self, *a): pass
class S(http.server.ThreadingHTTPServer):
    request_queue_size = 256; daemon_threads = True
srv = S(("127.0.0.1", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_port}/"
JS = """async (secs) => { let n = 0, bad = 0; const end = performance.now() + secs * 1000;
  const lane = async () => { while (performance.now() < end) { n++;
    try { await (await fetch('/x?' + Math.random(), {cache: 'no-store'})).text() } catch (e) { bad++ }
    await new Promise((r) => setTimeout(r, 40)) } };
  await Promise.all([lane(), lane(), lane(), lane()]); return [n, bad] }"""
arms = {"default": [], "feature off": LAUNCH_ARGS}
sent, errors = collections.Counter(), {a: collections.Counter() for a in arms}
with sync_playwright() as p:
    pages = {}
    for arm, args in arms.items():
        b = p.chromium.launch(args=args); pg = b.new_page()
        pg.on("requestfailed", lambda r, arm=arm: errors[arm].update([str(r.failure)]))
        pg.goto(base); pages[arm] = pg
    for i in range(ROUNDS):
        for arm in (arms if i % 2 else reversed(arms)):
            n, bad = pages[arm].evaluate(JS, SECONDS); sent[arm] += n
        print(i + 1, {a: (sent[a], dict(errors[a])) for a in arms}, flush=True)
for a in arms: print(f"RESULT {a}: {sent[a]} connections, failed {dict(errors[a])}")
