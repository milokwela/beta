#!/usr/bin/env python3
"""Монитор Minecraft-сервера для GitHub Actions. Только стандартная библиотека.

Каждый запуск: серия проб (по умолчанию 5 штук с паузой 10 сек), затем обновление
out/status.json: текущее состояние, данные о сервере, выборки за 14 дней и журнал
простоев с вероятной причиной. Файл публикуется в ветку `data`, сайт читает его оттуда.
"""
import json, os, socket, statistics, struct, sys, time, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = json.load(open(os.path.join(ROOT, "config.json"), encoding="utf-8"))
HOST = CFG["host"]
PORT = int(CFG.get("port", 25565))
OUT = os.environ.get("STATUS_OUT", os.path.join(ROOT, "out", "status.json"))
PROBES = int(os.environ.get("PROBES", "5"))
GAP = float(os.environ.get("PROBE_GAP", "10"))
# Резервный IP и доп. порты берутся из секретов GitHub (Settings → Secrets), в репозиторий и на сайт не попадают.
BACKUP_IP = os.environ.get("BACKUP_IP", "").strip()

def _parse_ports(spec):
    out = []
    for part in spec.replace(" ", "").split(","):
        if "-" in part:
            a, b = part.split("-", 1)
            if a.isdigit() and b.isdigit() and int(b) - int(a) <= 50:
                out += list(range(int(a), int(b) + 1))
        elif part.isdigit():
            out.append(int(part))
    return out

EXTRA_PORTS = _parse_ports(os.environ.get("EXTRA_PORTS", ""))
KEEP_SEC = 14 * 86400
HEAL_RUNS = 2            # сколько "здоровых" запусков подряд закрывают простой
MERGE_GAP = 600          # простои ближе 10 мин склеиваем (мерцание)

# ---------------- протокол Server List Ping ----------------
def _varint(n):
    out = b""
    while True:
        b = n & 0x7F
        n >>= 7
        out += bytes([b | (0x80 if n else 0)])
        if not n:
            return out

def _read_varint(s):
    r = 0
    for i in range(5):
        b = s.recv(1)
        if not b:
            raise IOError("closed")
        r |= (b[0] & 0x7F) << (7 * i)
        if not b[0] & 0x80:
            return r
    raise IOError("varint")

def probe(host=None, port=None, timeout=5, connect_to=None):
    host = host or HOST
    port = port or PORT
    t0 = time.monotonic()
    res = {"ok": False, "stage": None, "err": None, "connect_ms": None, "total_ms": None, "status": None}
    s = None
    stage = "connect"
    try:
        s = socket.create_connection((connect_to or host, port), timeout=timeout)
        res["connect_ms"] = (time.monotonic() - t0) * 1000
        stage = "status"
        s.settimeout(timeout)
        h = host.encode()
        hs = b"\x00" + _varint(767) + _varint(len(h)) + h + struct.pack(">H", port) + _varint(1)
        s.sendall(_varint(len(hs)) + hs + b"\x01\x00")
        _read_varint(s)
        _read_varint(s)
        ln = _read_varint(s)
        data = b""
        while len(data) < ln:
            chunk = s.recv(min(65536, ln - len(data)))
            if not chunk:
                raise IOError("closed")
            data += chunk
        res["status"] = json.loads(data)
        res["ok"] = True
    except socket.timeout:
        res["err"] = "timeout"
    except ConnectionRefusedError:
        res["err"] = "refused"
    except ConnectionResetError:
        res["err"] = "reset"
    except socket.gaierror:
        res["err"] = "dns"
    except Exception as e:
        res["err"] = "closed" if "closed" in str(e) else type(e).__name__.lower()
    finally:
        if s:
            try:
                s.close()
            except Exception:
                pass
    res["total_ms"] = (time.monotonic() - t0) * 1000
    if not res["ok"]:
        res["stage"] = stage
    return res

def control_ok():
    """Есть ли выход в интернет у самого монитора (чтобы не записывать его сбои как простой сервера)."""
    for h, p in (("1.1.1.1", 443), ("8.8.8.8", 53), ("github.com", 443)):
        try:
            socket.create_connection((h, p), timeout=4).close()
            return True
        except Exception:
            continue
    return False

def run_probes():
    results = []
    for i in range(PROBES):
        results.append(probe())
        if i < PROBES - 1:
            time.sleep(GAP)
    oks = [r for r in results if r["ok"]]
    errs, stages = {}, {}
    for r in results:
        if not r["ok"]:
            errs[r["err"]] = errs.get(r["err"], 0) + 1
            stages[r["stage"]] = stages.get(r["stage"], 0) + 1
    backup = None
    if not oks and BACKUP_IP:
        b = probe(connect_to=BACKUP_IP)
        backup = "ok" if b["ok"] else "fail"
    ports = None
    if EXTRA_PORTS:
        up = 0
        for pt in EXTRA_PORTS:
            try:
                socket.create_connection((BACKUP_IP or HOST, pt), timeout=3).close()
                up += 1
            except Exception:
                pass
        ports = [up, len(EXTRA_PORTS)]
    last_status = oks[-1]["status"] if oks else None
    online = None
    if last_status and isinstance(last_status.get("players"), dict):
        online = last_status["players"].get("online")
    return {
        "t": int(time.time()), "n": len(results), "ok": len(oks),
        "ms": round(statistics.median([r["total_ms"] for r in oks])) if oks else None,
        "conn": round(statistics.median([r["connect_ms"] for r in oks])) if oks else None,
        "online": online, "errs": errs, "stages": stages,
        "control": True if oks else control_ok(), "status": last_status,
        "backup": backup, "ports": ports,
    }

# ---------------- разбор ответа сервера ----------------
COLORS = {"0": "#000000", "1": "#0000AA", "2": "#00AA00", "3": "#00AAAA", "4": "#AA0000", "5": "#AA00AA",
          "6": "#FFAA00", "7": "#AAAAAA", "8": "#555555", "9": "#5555FF", "a": "#55FF55", "b": "#55FFFF",
          "c": "#FF5555", "d": "#FF55FF", "e": "#FFFF55", "f": "#FFFFFF"}
NAMED = {"black": "0", "dark_blue": "1", "dark_green": "2", "dark_aqua": "3", "dark_red": "4",
         "dark_purple": "5", "gold": "6", "gray": "7", "dark_gray": "8", "blue": "9", "green": "a",
         "aqua": "b", "red": "c", "light_purple": "d", "yellow": "e", "white": "f"}

def motd_segments(desc):
    """description -> [{t, c, b, i, u}] (цвета и стили как в игре)."""
    segs = []

    def add_text(text, style):
        cur = dict(style)
        buf = ""
        i = 0
        while i < len(text):
            ch = text[i]
            if ch == "\u00a7" and i + 1 < len(text):
                if buf:
                    segs.append({"t": buf, **{k: v for k, v in cur.items() if v}})
                    buf = ""
                code = text[i + 1].lower()
                if code in COLORS:
                    cur = {"c": COLORS[code]}
                elif code == "l":
                    cur["b"] = True
                elif code == "o":
                    cur["i"] = True
                elif code == "n":
                    cur["u"] = True
                elif code == "r":
                    cur = {}
                i += 2
                continue
            buf += ch
            i += 1
        if buf:
            segs.append({"t": buf, **{k: v for k, v in cur.items() if v}})

    def walk(node, parent):
        style = dict(parent)
        if isinstance(node, str):
            add_text(node, style)
            return
        if isinstance(node, list):
            for x in node:
                walk(x, parent)
            return
        if isinstance(node, dict):
            col = node.get("color")
            if col:
                style["c"] = COLORS[NAMED[col]] if col in NAMED else (col if col.startswith("#") else style.get("c"))
            for k, key in (("b", "bold"), ("i", "italic"), ("u", "underlined")):
                if node.get(key) is True:
                    style[k] = True
            if node.get("text"):
                add_text(node["text"], style)
            for ex in node.get("extra", []) or []:
                walk(ex, style)
    walk(desc, {})
    return segs

def build_info(status, prev_info):
    info = dict(prev_info or {})
    if not status:
        return info
    ver = status.get("version") if isinstance(status.get("version"), dict) else {}
    pl = status.get("players") if isinstance(status.get("players"), dict) else {}
    segs = motd_segments(status.get("description"))
    info.update({
        "version": ver.get("name"), "protocol": ver.get("protocol"),
        "players_max": pl.get("max"), "players_online": pl.get("online"),
        "sample": [p.get("name") for p in (pl.get("sample") or []) if isinstance(p, dict) and p.get("name")],
        "motd": segs, "motd_clean": "".join(s["t"] for s in segs).strip(),
        "secure_chat": status.get("enforcesSecureChat"), "previews_chat": status.get("previewsChat"),
        "favicon": status.get("favicon") if isinstance(status.get("favicon"), str) else info.get("favicon"),
        "info_t": int(time.time()),
    })
    fd = status.get("forgeData") or status.get("modinfo")
    if isinstance(fd, dict):
        mods = fd.get("mods") or fd.get("modList") or []
        info["mods"] = [m.get("modId") or m.get("modid") for m in mods if isinstance(m, dict)][:200]
    known = {"version", "players", "description", "favicon", "enforcesSecureChat", "previewsChat",
             "forgeData", "modinfo"}
    info["extra_fields"] = sorted(k for k in status.keys() if k not in known)
    return info

def refresh_network_info(info):
    """IP и данные хостинга. Обновляем не чаще раза в 6 часов."""
    if time.time() - info.get("geo_t", 0) < 6 * 3600 and info.get("ip"):
        return
    try:
        ip = socket.gethostbyname(HOST)
        info["ip"] = ip
        info["geo_t"] = int(time.time())
        req = urllib.request.Request(
            f"http://ip-api.com/json/{ip}?lang=ru&fields=status,country,regionName,city,isp,org,as",
            headers={"User-Agent": "mc-status-monitor"})
        with urllib.request.urlopen(req, timeout=10) as r:
            g = json.load(r)
        if g.get("status") == "success":
            info["geo"] = {k: g.get(k) for k in ("country", "regionName", "city", "isp", "org", "as")}
    except Exception as e:
        print("net info:", e, file=sys.stderr)

# ---------------- журнал простоев ----------------
# Тексты причин лежат на сайте (index.html, объект CAUSE); здесь только коды.

def classify(inc):
    errs = inc["errs"]
    stages = inc["stages"]
    bk = inc.get("backup", {})
    if bk.get("ok", 0) > 0 and bk.get("ok", 0) >= bk.get("fail", 0):
        return "domain_only"
    total = sum(errs.values())
    dur = (inc.get("end") or inc["last"]) - inc["start"]
    if total == 0 or inc["type"] == "degraded":
        return "overload"
    share = lambda k: errs.get(k, 0) / total
    if share("dns") > 0.5:
        return "dns"
    if share("refused") > 0.6:
        return "restart" if dur <= 20 * 60 else "stopped"
    if stages.get("status", 0) > 0.6 * total and share("timeout") + share("closed") > 0.5:
        return "hang"
    if share("reset") > 0.4:
        return "reset"
    if share("timeout") > 0.5 and stages.get("connect", 0) >= 0.5 * total:
        return "unreachable"
    if inc["type"] == "degraded":
        return "overload"
    return "mixed"

def health_of(run, base):
    if run["ok"] == 0:
        return "down"
    loss = 1 - run["ok"] / run["n"]
    if loss >= 0.4:
        return "degraded"
    if base and run["ms"] and run["ms"] > max(base * 4, base + 1500):
        return "degraded"
    return "up"

def update_state(st, run):
    """Чистая функция состояния: добавляет выборку, ведёт журнал простоев."""
    t = run["t"]
    samples = st.setdefault("samples", [])
    incidents = st.setdefault("incidents", [])
    base = st.get("baseline_ms")

    if not run["control"]:       # сам монитор без сети: выборку помечаем, простой не ведём
        samples.append([t, -1, run["n"], None, None, None, 0])
        st["current"] = dict(st.get("current") or {}, monitor_issue=True, t=t)
        return st

    health = health_of(run, base)
    samples.append([t, run["ok"], run["n"], run["ms"], run["conn"], run["online"], run["errs"] or 0])
    if health == "up" and run["ms"]:
        if base is None:
            st["baseline_ms"] = run["ms"]
        elif run["ms"] < base * 1.5:
            st["baseline_ms"] = round(base * 0.9 + run["ms"] * 0.1)

    prev_online = None
    for s in reversed(samples[:-1]):
        if s[5] is not None:
            prev_online = s[5]
            break

    op = st.get("open")
    if health != "up":
        if not op:
            last = incidents[-1] if incidents else None
            if last and last.get("end") and t - last["end"] <= MERGE_GAP:
                incidents.pop()                      # склеиваем с предыдущим
                op = last
                op["end"] = None
                op["flaps"] = op.get("flaps", 0) + 1
            else:
                op = {"id": (incidents[-1]["id"] + 1) if incidents else 1, "type": health, "start": t,
                      "end": None, "runs": 0, "errs": {}, "stages": {}, "peak_ms": None,
                      "players_before": prev_online, "flaps": 0}
        if op.get("heal"):
            op["flaps"] = op.get("flaps", 0) + 1       # сервер ненадолго оживал и снова упал
        op["last"] = t
        op["runs"] += 1
        op["heal"] = 0
        if health == "down":
            op["type"] = "down"
        for k, v in run["errs"].items():
            op["errs"][k] = op["errs"].get(k, 0) + v
        for k, v in run["stages"].items():
            op["stages"][k] = op["stages"].get(k, 0) + v
        if run.get("backup"):
            op.setdefault("backup", {})
            op["backup"][run["backup"]] = op["backup"].get(run["backup"], 0) + 1
        if run["ms"]:
            op["peak_ms"] = max(op["peak_ms"] or 0, run["ms"])
        op["cause"] = classify(op)
        op["conf"] = "low" if op["runs"] <= 1 else "normal"
        st["open"] = op
    elif op:
        op["heal"] = op.get("heal", 0) + 1
        if op["heal"] == 1:
            op["heal_t"] = t
        if op["heal"] >= HEAL_RUNS:
            op["end"] = op.pop("heal_t", t)
            op.pop("heal", None)
            op["cause"] = classify(op)
            op["conf"] = "low" if op["runs"] <= 1 else "normal"
            incidents.append(op)
            st["open"] = None
        else:
            op["cause"] = classify(op)
            st["open"] = op

    st["current"] = {"t": t, "state": health, "ok": run["ok"], "n": run["n"], "ms": run["ms"],
                     "conn": run["conn"], "online": run["online"], "errs": run["errs"]}
    return st

PLAYTIME_MAX_GAP = 20 * 60   # если игрок не попадался в выборке дольше этого — не досчитываем время, а начинаем заново

def update_playtime(st, status, now):
    """Копит время игроков по именам из players.sample. Точность = интервал запуска монитора
    (обычно ~5-10 минут у GitHub Actions), а не поминутная: между запусками скрипт не работает."""
    pt = st.setdefault("playtime", {})
    sample = []
    if status and isinstance(status.get("players"), dict):
        sample = [p.get("name") for p in (status["players"].get("sample") or [])
                  if isinstance(p, dict) and p.get("name")]
    online_now = {n for n in sample if n}
    for name in online_now:
        rec = pt.get(name) or {"seconds": 0, "first_seen": now}
        last = rec.get("last_seen")
        if last and 0 < (now - last) <= PLAYTIME_MAX_GAP:
            rec["seconds"] = rec.get("seconds", 0) + (now - last)
        rec["last_seen"] = now
        rec["online"] = True
        pt[name] = rec
    for name, rec in pt.items():
        rec["online"] = name in online_now
    # не раздуваем файл теми, кто мелькнул один раз и больше никогда не появлялся
    cut = now - 60 * 86400
    for name in list(pt.keys()):
        if pt[name].get("seconds", 0) == 0 and pt[name].get("last_seen", now) < cut:
            del pt[name]

def prune(st, now):
    cut = now - KEEP_SEC
    st["samples"] = [s for s in st.get("samples", []) if s[0] >= cut]
    st["incidents"] = st.get("incidents", [])[-200:]

def uptime(st, now, days):
    cut = now - days * 86400
    ok = n = 0
    for s in st.get("samples", []):
        if s[0] >= cut and s[1] >= 0:
            ok += s[1]
            n += s[2]
    return round(ok / n * 100, 3) if n else None

def main():
    st = {}
    if os.path.exists(OUT):
        try:
            st = json.load(open(OUT, encoding="utf-8"))
        except Exception as e:
            print("старый status.json не прочитан:", e, file=sys.stderr)
    run = run_probes()
    now = run["t"]
    st["v"] = 1
    st["host"], st["port"] = HOST, PORT
    st.setdefault("info", {})
    if run["status"]:
        st["info"] = build_info(run["status"], st["info"])
    refresh_network_info(st["info"])
    if not CFG.get("show_ip", True):
        st["info"].pop("ip", None)
        st["info"].pop("geo", None)
    update_state(st, run)
    update_playtime(st, run["status"], now)
    if run.get("ports"):
        st["extra_ports"] = {"open": run["ports"][0], "total": run["ports"][1], "t": now}
    prune(st, now)
    st["generated"] = now
    st["uptime"] = {"d1": uptime(st, now, 1), "d7": uptime(st, now, 7), "d14": uptime(st, now, 14)}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, separators=(",", ":"))
    c = st["current"]
    print(f"{HOST}:{PORT} → {c.get('state')} ({run['ok']}/{run['n']}), {run['ms']} мс, онлайн {run['online']}")

if __name__ == "__main__":
    main()
