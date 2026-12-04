"""레이더 입력 전환 중계기 (RaFi 데모용, 표준 라이브러리만 사용)

대시보드 PC에서 실행한다. Radar Studio와 탐지기(rafi.radar.run)는 이 중계기(이 PC의 29172)에 붙고,
중계기가 에뮬레이터 또는 실제 레이더 중 하나의 패킷을 골라 모두에게 그대로 넘긴다.
소스를 바꿔도 Studio 연결은 끊기지 않는다.

    에뮬레이터 (다른 PC, 또는 같은 PC면 SG_EMULATOR_PORT=29173) ─┐
                                          ├─ radar_switch.py (0.0.0.0:29172) ─┬─ Radar Studio
    실제 레이더 (<IP>:29172) ─────────────┘                                    └─ rafi.radar.run --host 127.0.0.1

실행:
    python scripts/radar_switch.py --radar 192.168.30.1 --emu <에뮬레이터 PC IP>:29172

전환: 브라우저에서 http://127.0.0.1:29180/ 을 열고 버튼을 누른다. 또는 PowerShell(같은 PC):
    irm http://127.0.0.1:29180/use/radar
    irm http://127.0.0.1:29180/use/emu
    irm http://127.0.0.1:29180/toggle
    irm http://127.0.0.1:29180/status

- 두 소스 모두에 항상 붙어 있다. 전환은 다음 패킷부터 바로 적용된다.
- 패킷 단위(36바이트 헤더 + packageSize)로만 넘기므로, 전환 순간 패킷이 잘려 섞이지 않는다.
- 실제 레이더에는 중계기 하나만 붙는다(레이더가 클라이언트 여러 개를 받는지와 무관).
- 전환해도 아무 연결도 끊지 않는다. 탐지기의 판단 상태(배경, 서 있던 키)는 그대로 이어지므로
  사람이 없는 빈 칸 장면에서 전환한다. 사람이 있는 장면에서 바꾸면 '사람 점 사라짐' 같은
  가짜 판단이 날 수 있다.
- --drop-on-switch IP ... 를 주면 전환할 때 그 주소에서 붙은 클라이언트를 한 번 끊는다
  (끊긴 탐지기는 열린 사건을 닫고 다시 붙는다). Studio와 탐지기가 같은 PC면 둘 다 127.0.0.1이라 쓰지 않는다.
"""

import argparse
import asyncio
import json
import struct
import time

PACKET_MAGIC = struct.pack("<I", 0xABCD4321)
HEADER_SIZE = 36            # RetinaPacketHeaderRaw: uint32 × 9
SIZE_OFFSET = 16            # packageSize
MAX_PACKET = 16 * 1024 * 1024


PAGE = """<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><title>레이더 입력 전환</title>
<style>
body{font-family:"Malgun Gothic",sans-serif;margin:32px;background:#f4f5f7;color:#1b1f24}
h1{font-size:22px;margin:0 0 6px}
p.hint{color:#5b6470;margin:0 0 20px}
.row{display:flex;gap:16px;margin-bottom:20px}
button{flex:1;font-size:22px;padding:28px 12px;border:2px solid #c9ced6;border-radius:12px;
 background:#fff;cursor:pointer;font-family:inherit}
button.on{border-color:#1a6be0;background:#e7f0fd;font-weight:700}
button:disabled{opacity:.5;cursor:default}
table{border-collapse:collapse;background:#fff;border-radius:8px}
td,th{padding:8px 14px;border-bottom:1px solid #e4e7eb;text-align:left}
#msg{margin-top:14px;min-height:1.4em;color:#1a6be0}
.bad{color:#c42b1c}
</style></head><body>
<h1>레이더 입력 전환</h1>
<p class="hint">에뮬레이터 버튼에서 손을 뗀 <b>빈 칸 장면</b>에서 바꾸세요. Studio와 대시보드가 함께 바뀝니다.</p>
<div class="row">
 <button id="emu" onclick="use('emu')">녹화 (에뮬레이터)</button>
 <button id="radar" onclick="use('radar')">실제 레이더</button>
</div>
<table><thead><tr><th>소스</th><th>주소</th><th>연결</th><th>초당 패킷 (5초마다 갱신)</th></tr></thead>
<tbody id="src"></tbody></table>
<p>받는 프로그램: <span id="cl">-</span></p>
<div id="msg"></div>
<script>
const names={emu:"녹화 (에뮬레이터)",radar:"실제 레이더"};
function show(s){
 for(const k of ["emu","radar"]){const b=document.getElementById(k);
  b.classList.toggle("on",s.active===k);b.disabled=!s.sources[k];}
 document.getElementById("src").innerHTML=Object.entries(s.sources).map(([k,v])=>v?
  `<tr><td>${s.active===k?"▶ ":""}${names[k]}</td><td>${v.addr}</td>`+
  `<td class="${v.connected?"":"bad"}">${v.connected?"연결됨":"연결 안 됨"}</td><td>${v.packets_per_s}</td></tr>`:"").join("");
 document.getElementById("cl").textContent=s.clients.length+"개";
}
async function refresh(){try{show(await (await fetch("/status")).json());}
 catch(e){document.getElementById("msg").textContent="중계기에 연결할 수 없습니다";}}
async function use(k){const r=await (await fetch("/use/"+k)).json();
 document.getElementById("msg").textContent=r.message;show(r);}
refresh();setInterval(refresh,1000);
</script></body></html>
"""


def split_packets(buf: bytearray):
    """buf 앞에서 완성된 패킷을 꺼낸다. 남은 조각은 buf에 둔다."""
    out = []
    while True:
        i = buf.find(PACKET_MAGIC)
        if i < 0:
            if len(buf) > 7:
                del buf[:-7]
            return out
        if i < 4:                      # 매직 앞 4바이트(_reserved0)가 아직 없음
            del buf[:i + 1]            # 헤더 시작을 알 수 없으니 이 매직은 버림
            continue
        if i > 4:
            del buf[:i - 4]
        if len(buf) < HEADER_SIZE:
            return out
        size = struct.unpack_from("<I", buf, SIZE_OFFSET)[0]
        if size > MAX_PACKET:
            del buf[:8]                # 깨진 헤더: 건너뛰고 다시 찾음
            continue
        total = HEADER_SIZE + size
        if len(buf) < total:
            return out
        out.append(bytes(buf[:total]))
        del buf[:total]


class Source:
    def __init__(self, name, host, port):
        self.name, self.host, self.port = name, host, port
        self.connected = False
        self.packets = 0
        self.rate = 0.0
        self._last_count = 0
        self._last_time = time.monotonic()

    def tick_rate(self):
        now = time.monotonic()
        dt = now - self._last_time
        if dt > 0:
            self.rate = (self.packets - self._last_count) / dt
        self._last_count, self._last_time = self.packets, now


class Client:
    def __init__(self, writer, maxq):
        self.writer = writer
        self.peer = writer.get_extra_info("peername")[0]
        self.queue = asyncio.Queue(maxsize=maxq)
        self.dropped = 0

    def push(self, pkt):
        if self.queue.full():          # 느린 클라이언트: 오래된 프레임부터 버림
            try:
                self.queue.get_nowait()
                self.dropped += 1
            except asyncio.QueueEmpty:
                pass
        self.queue.put_nowait(pkt)


class Relay:
    def __init__(self, args):
        self.args = args
        self.sources = {
            "emu": Source("emu", *parse_addr(args.emu, 29173)),
            "radar": Source("radar", args.radar, args.radar_port) if args.radar else None,
        }
        self.active = args.start
        self.clients = set()
        self.switched_at = time.time()

    # ---------- 위쪽 (소스) ----------
    async def run_source(self, src: Source):
        while True:
            try:
                reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(src.host, src.port), timeout=3)
            except (TimeoutError, OSError):
                await asyncio.sleep(1)
                continue
            src.connected = True
            print(f"[{src.name}] 연결됨 {src.host}:{src.port}", flush=True)
            buf = bytearray()
            try:
                while True:
                    chunk = await reader.read(65536)
                    if not chunk:
                        break
                    buf += chunk
                    for pkt in split_packets(buf):
                        src.packets += 1
                        if self.active == src.name:
                            for c in list(self.clients):
                                c.push(pkt)
            except OSError:
                pass
            finally:
                src.connected = False
                writer.close()
                print(f"[{src.name}] 끊김, 1초 뒤 다시 연결", flush=True)
            await asyncio.sleep(1)

    # ---------- 아래쪽 (Studio, rt_run) ----------
    async def on_client(self, reader, writer):
        c = Client(writer, self.args.queue)
        self.clients.add(c)
        print(f"[클라이언트] {c.peer} 붙음 (총 {len(self.clients)})", flush=True)

        async def drain_input():           # 클라이언트는 보내는 것이 없음. 끊김 감지용
            try:
                while await reader.read(4096):
                    pass
            except OSError:
                pass

        reader_task = asyncio.ensure_future(drain_input())
        try:
            while not reader_task.done():
                get = asyncio.ensure_future(c.queue.get())
                done, _ = await asyncio.wait({get, reader_task},
                                             return_when=asyncio.FIRST_COMPLETED)
                if get not in done:
                    get.cancel()
                    break
                writer.write(get.result())
                await writer.drain()
        except OSError:
            pass
        finally:
            reader_task.cancel()
            self.clients.discard(c)
            writer.close()
            print(f"[클라이언트] {c.peer} 떨어짐 (총 {len(self.clients)})", flush=True)

    # ---------- 전환 ----------
    def switch(self, target):
        if target == "toggle":
            target = "radar" if self.active == "emu" else "emu"
        if target not in self.sources or self.sources[target] is None:
            return False, f"알 수 없는 소스 또는 --radar 미지정: {target}"
        if target == self.active:
            return True, f"이미 {target}"
        old, self.active = self.active, target
        self.switched_at = time.time()
        dropped = []
        for c in list(self.clients):
            if c.peer in self.args.drop_on_switch:
                dropped.append(c.peer)
                c.writer.close()
        msg = f"{old} → {target}"
        if dropped:
            msg += f" (다시 붙게 끊은 클라이언트: {', '.join(dropped)})"
        print(f"[전환] {msg}", flush=True)
        return True, msg

    def status(self):
        return {
            "active": self.active,
            "sources": {
                k: None if s is None else {
                    "addr": f"{s.host}:{s.port}", "connected": s.connected,
                    "packets_per_s": round(s.rate, 1)}
                for k, s in self.sources.items()},
            "clients": [{"peer": c.peer, "dropped": c.dropped} for c in self.clients],
        }

    async def on_control(self, reader, writer):
        try:
            line = (await asyncio.wait_for(reader.readline(), 3)).decode("latin-1")
            while (await asyncio.wait_for(reader.readline(), 3)) not in (b"\r\n", b"\n", b""):
                pass
            path = line.split(" ")[1] if " " in line else "/"
            if path in ("/", "/index.html"):
                html = PAGE.encode("utf-8")
                writer.write(
                    b"HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\n"
                    + f"Content-Length: {len(html)}\r\nConnection: close\r\n\r\n".encode()
                    + html
                )
                await writer.drain()
                return
            if path.startswith("/use/"):
                ok, msg = self.switch(path[len("/use/"):])
                body = {"ok": ok, "message": msg, **self.status()}
            elif path == "/toggle":
                ok, msg = self.switch("toggle")
                body = {"ok": ok, "message": msg, **self.status()}
            else:
                ok, body = True, self.status()
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            code = "200 OK" if ok else "400 Bad Request"
            writer.write(f"HTTP/1.1 {code}\r\nContent-Type: application/json; charset=utf-8\r\n"
                         f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n".encode() + data)
            await writer.drain()
        except (TimeoutError, OSError, IndexError):
            pass
        finally:
            writer.close()

    async def report(self):
        while True:
            await asyncio.sleep(self.args.report)
            parts = []
            for k, s in self.sources.items():
                if s is None:
                    continue
                s.tick_rate()
                mark = "*" if k == self.active else " "
                state = f"{s.rate:4.1f} pkt/s" if s.connected else "연결 안 됨"
                parts.append(f"{mark}{k} {state}")
            print(f"[상태] {' | '.join(parts)} | 클라이언트 {len(self.clients)}", flush=True)


def parse_addr(text, default_port):
    host, _, port = text.rpartition(":")
    return (host, int(port)) if host else (text, default_port)


async def main():
    ap = argparse.ArgumentParser(description="레이더 입력 전환 중계기")
    ap.add_argument("--radar", help="실제 레이더 IP (없으면 에뮬레이터만)")
    ap.add_argument("--radar-port", type=int, default=29172)
    ap.add_argument("--emu", default="127.0.0.1:29173", help="에뮬레이터 주소 (기본 127.0.0.1:29173)")
    ap.add_argument("--listen", default="0.0.0.0:29172", help="Studio·rt_run이 붙을 주소")
    ap.add_argument("--control", default="127.0.0.1:29180", help="전환 명령을 받을 주소")
    ap.add_argument("--start", choices=["emu", "radar"], default="emu")
    ap.add_argument("--drop-on-switch", nargs="*", default=[],
                    help="전환 때 끊어서 다시 붙게 할 클라이언트 IP (기본: 끊지 않음)")
    ap.add_argument("--queue", type=int, default=30, help="클라이언트별 대기 패킷 수 (넘치면 오래된 것부터 버림)")
    ap.add_argument("--report", type=float, default=5.0, help="상태 출력 간격(초)")
    args = ap.parse_args()
    if args.start == "radar" and not args.radar:
        ap.error("--start radar에는 --radar가 필요합니다")

    relay = Relay(args)
    lh, lp = parse_addr(args.listen, 29172)
    ch, cp = parse_addr(args.control, 29180)
    try:
        server = await asyncio.start_server(relay.on_client, lh, lp)
    except OSError as e:
        raise SystemExit(f"[중지] {lh}:{lp}를 열 수 없습니다 ({e}). "
                         f"에뮬레이터가 29172를 쓰고 있으면 SG_EMULATOR_PORT=29173으로 켜세요.") from e
    control = await asyncio.start_server(relay.on_control, ch, cp)

    print(f"[시작] 입력 {lh}:{lp} · 전환 http://{ch}:{cp}/use/emu|radar · 지금 {relay.active}", flush=True)
    for s in relay.sources.values():
        if s:
            print(f"  소스 {s.name}: {s.host}:{s.port}", flush=True)

    tasks = [asyncio.ensure_future(relay.run_source(s)) for s in relay.sources.values() if s]
    tasks.append(asyncio.ensure_future(relay.report()))
    async with server, control:
        await asyncio.gather(server.serve_forever(), control.serve_forever(), *tasks)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("[종료]")
