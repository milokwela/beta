#!/usr/bin/env python3
"""Minecraft Java status monitor for the meinestarten status page.

Uses only the Python standard library. Run from the repository root.
"""
from __future__ import annotations

import json
import math
import os
import socket
import statistics
import struct
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "out"
CONFIG = ROOT / "config.json"
HISTORY_SECONDS = 30 * 86400
INCIDENT_SECONDS = 14 * 86400
MAX_PLAYTIME_GAP = 10 * 60
SOCKET_TIMEOUT = 5.0


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def varint(value: int) -> bytes:
    out = bytearray()
    value &= 0xFFFFFFFF
    while True:
        part = value & 0x7F
        value >>= 7
        if value:
            out.append(part | 0x80)
        else:
            out.append(part)
            return bytes(out)


def read_varint(sock: socket.socket) -> int:
    result = 0
    for shift in range(0, 35, 7):
        byte = sock.recv(1)
        if not byte:
            raise ConnectionError("closed")
        value = byte[0]
        result |= (value & 0x7F) << shift
        if not value & 0x80:
            return result
    raise ValueError("invalid varint")


def recv_exact(sock: socket.socket, count: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < count:
        part = sock.recv(count - len(chunks))
        if not part:
            raise ConnectionError("closed")
        chunks.extend(part)
    return bytes(chunks)


def flatten_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(flatten_text(item) for item in value)
    if isinstance(value, dict):
        text = str(value.get("text", ""))
        extra = value.get("extra", [])
        return text + (flatten_text(extra) if extra else "")
    return ""


def classify_error(exc: BaseException) -> str:
    if isinstance(exc, socket.gaierror):
        return "dns"
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return "timeout"
    if isinstance(exc, ConnectionRefusedError):
        return "refused"
    if isinstance(exc, ConnectionResetError):
        return "reset"
    if isinstance(exc, ConnectionError):
        return "closed"
    return "unreachable"


def minecraft_status(host: str, port: int, connect_host: str | None = None) -> dict[str, Any]:
    """Perform a Minecraft Java status handshake and read the status JSON."""
    target = connect_host or host
    started = time.monotonic()
    with socket.create_connection((target, port), timeout=SOCKET_TIMEOUT) as sock:
        sock.settimeout(SOCKET_TIMEOUT)
        host_bytes = host.encode("utf-8")
        handshake = (
            varint(0)
            + varint(-1)
            + varint(len(host_bytes))
            + host_bytes
            + struct.pack(">H", port)
            + varint(1)
        )
        sock.sendall(varint(len(handshake)) + handshake)
        sock.sendall(b"\x01\x00")
        packet_length = read_varint(sock)
        if packet_length < 1 or packet_length > 2_000_000:
            raise ValueError("invalid status packet length")
        packet_id = read_varint(sock)
        if packet_id != 0:
            raise ValueError("unexpected status packet")
        json_length = packet_length - len(varint(packet_id))
        payload = recv_exact(sock, json_length)
        response = json.loads(payload.decode("utf-8"))
    elapsed_ms = round((time.monotonic() - started) * 1000, 1)
    if not isinstance(response, dict):
        raise ValueError("invalid status response")
    return {"response": response, "ms": elapsed_ms}


def mcsrvstat_fallback(host: str, port: int) -> dict[str, Any] | None:
    """Fallback status source used by the page's manual live-check button."""
    address = host if port == 25565 else f"{host}:{port}"
    url = "https://api.mcsrvstat.us/3/" + urllib.parse.quote(address, safe=":")
    request = urllib.request.Request(
        url, headers={"User-Agent": "meinestarten-status-monitor/1.0"}
    )
    with urllib.request.urlopen(request, timeout=8.0) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict) or not payload.get("online"):
        return None
    players = payload.get("players") if isinstance(payload.get("players"), dict) else {}
    names = players.get("list")
    if not isinstance(names, list):
        names = None
    else:
        names = [
            str(item.get("name", "")).strip() if isinstance(item, dict) else str(item).strip()
            for item in names if item
        ]
        names = [name for name in names if name]
    motd = payload.get("motd") if isinstance(payload.get("motd"), dict) else {}
    clean = motd.get("clean") or motd.get("raw") or []
    if isinstance(clean, str):
        clean = [clean]
    description = {"text": "\\n".join(str(part) for part in clean)}
    protocol = payload.get("protocol")
    if isinstance(protocol, dict):
        protocol = protocol.get("version")
    response_data = {
        "version": {"name": payload.get("version"), "protocol": protocol},
        "players": {
            "online": int(players.get("online", 0) or 0),
            "max": int(players.get("max", 0) or 0),
            "sample": names
        },
        "description": description,
        "favicon": payload.get("icon")
    }
    return {"response": response_data, "ms": None, "ip": payload.get("ip")}


def parse_extra_ports(value: str) -> list[int]:
    ports: set[int] = set()
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            left, right = part.split("-", 1)
            try:
                start, end = int(left), int(right)
            except ValueError:
                continue
            if 1 <= start <= end <= 65535 and end - start <= 100:
                ports.update(range(start, end + 1))
        else:
            try:
                port = int(part)
            except ValueError:
                continue
            if 1 <= port <= 65535:
                ports.add(port)
    return sorted(ports)[:100]


def tcp_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=2.0):
            return True
    except OSError:
        return False


def uptime_for(samples: list[list[Any]], seconds: int, now: int) -> float | None:
    relevant = [s for s in samples if len(s) >= 3 and now - seconds <= s[0] <= now and s[1] >= 0 and s[2] > 0]
    if not relevant:
        return None
    total = sum(max(0, int(s[2])) for s in relevant)
    ok = sum(min(max(0, int(s[1])), max(0, int(s[2]))) for s in relevant)
    return round(ok * 100.0 / total, 3) if total else None


def update_playtime(previous: dict[str, Any], names: list[str] | None, now: int, previous_time: int) -> dict[str, Any]:
    """Track only player names actually exposed by the server status response."""
    result: dict[str, Any] = {}
    for name, old in previous.items():
        if isinstance(name, str) and isinstance(old, dict):
            result[name] = dict(old)
    elapsed = max(0, min(now - previous_time, MAX_PLAYTIME_GAP)) if previous_time else 0
    if names is not None:
        visible = {str(n).strip() for n in names if str(n).strip()}
        for name, record in result.items():
            was_online = record.get("online") is True
            if was_online:
                record["seconds"] = max(0, int(record.get("seconds", 0))) + elapsed
            if was_online and name not in visible:
                record["online"] = False
                record["last_session_end"] = now
        for name in visible:
            record = result.setdefault(name, {"seconds": 0, "first_seen": now, "sessions": 0, "days_seen": []})
            if record.get("online") is not True:
                record["sessions"] = max(0, int(record.get("sessions", 0))) + 1
                record["last_join"] = now
            record.setdefault("first_seen", now)
            record["last_seen"] = now
            record["online"] = True
            record["seconds"] = max(0, int(record.get("seconds", 0)))
            day = time.strftime("%Y-%m-%d", time.gmtime(now))
            days = record.get("days_seen", [])
            if not isinstance(days, list):
                days = []
            if day not in days:
                days.append(day)
            record["days_seen"] = days[-90:]
    else:
        # Without visible names we can retain previous records, but cannot infer joins.
        for record in result.values():
            if now - int(record.get("last_seen", 0) or 0) > 600:
                record["online"] = False
    return result


def update_player_analytics(previous: dict[str, Any], playtime: dict[str, Any],
                            online: int, now: int, names_visible: bool) -> dict[str, Any]:
    stats = dict(previous) if isinstance(previous, dict) else {}
    daily = [dict(x) for x in stats.get("daily", []) if isinstance(x, dict)]
    day = time.strftime("%Y-%m-%d", time.gmtime(now))
    today = next((x for x in daily if x.get("day") == day), None)
    if today is None:
        today = {"day": day, "joins": 0, "players": [], "peak": 0}
        daily.append(today)
    joins_now = [name for name, record in playtime.items()
                 if isinstance(record, dict) and int(record.get("last_join", 0) or 0) == now]
    if names_visible:
        today["joins"] = int(today.get("joins", 0)) + len(joins_now)
        known = set(today.get("players", []))
        known.update(joins_now)
        today["players"] = sorted(known)
    today["peak"] = max(int(today.get("peak", 0)), max(0, int(online)))
    daily = sorted(daily, key=lambda x: str(x.get("day", "")))[-90:]
    cutoff24, cutoff7 = now - 86400, now - 7 * 86400
    active24 = sum(1 for r in playtime.values() if int(r.get("last_seen", 0) or 0) >= cutoff24)
    active7 = sum(1 for r in playtime.values() if int(r.get("last_seen", 0) or 0) >= cutoff7)
    stats.update({
        "daily": daily,
        "unique_players": len(playtime),
        "total_joins": sum(max(0, int(r.get("sessions", 0))) for r in playtime.values()),
        "active_24h": active24,
        "active_7d": active7,
        "peak_online": max(int(stats.get("peak_online", 0)), max(0, int(online))),
        "tracked_since": int(stats.get("tracked_since", now) or now),
        "names_visible": bool(names_visible),
        "last_updated": now
    })
    return stats


def error_counts(error: str | None) -> dict[str, int]:
    return {error: 1} if error else {}


def update_incidents(old: dict[str, Any], state: str, now: int, error: str | None,
                     latency: float | None, online_before: int | None,
                     backup: dict[str, Any] | None) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    incidents = [i for i in old.get("incidents", []) if isinstance(i, dict)]
    opened = old.get("open") if isinstance(old.get("open"), dict) else None
    active_type = "down" if state == "down" else "degraded" if state == "degraded" else None

    if active_type:
        if opened and opened.get("type") == active_type:
            opened["last"] = now
            if error:
                errs = opened.setdefault("errs", {})
                errs[error] = int(errs.get(error, 0)) + 1
            if latency is not None:
                opened["peak_ms"] = max(float(opened.get("peak_ms", 0)), latency)
            if backup:
                opened["backup"] = backup
        else:
            if opened:
                opened["end"] = now
                incidents.append(opened)
            cause = "domain_only" if backup and backup.get("ok") else (
                "overload" if active_type == "degraded" else error or "unreachable"
            )
            opened = {
                "type": active_type, "cause": cause, "start": now, "last": now,
                "errs": error_counts(error), "players_before": online_before,
                "peak_ms": latency, "flaps": 0, "backup": backup or {}
            }
    elif opened:
        opened["end"] = now
        incidents.append(opened)
        opened = None

    cutoff = now - INCIDENT_SECONDS
    incidents = [i for i in incidents if int(i.get("end", i.get("last", 0)) or 0) >= cutoff]
    return incidents[-200:], opened


def main() -> int:
    if "--self-test" in sys.argv:
        assert varint(0) == b"\x00"
        assert varint(127) == b"\x7f"
        assert varint(128) == b"\x80\x01"
        assert flatten_text({"text": "Hi", "extra": [{"text": "!"}]}) == "Hi!"
        p = update_playtime({}, ["Alex"], 1000, 0)
        p = update_playtime(p, ["Alex"], 1300, 1000)
        assert p["Alex"]["seconds"] == 300
        p = update_playtime(p, ["Alex"], 1600, 1300)
        assert p["Alex"]["seconds"] == 600
        assert p["Alex"]["sessions"] == 1
        p = update_playtime(p, [], 1900, 1600)
        p = update_playtime(p, ["Alex"], 2200, 1900)
        assert p["Alex"]["sessions"] == 2
        a = update_player_analytics({}, p, 2, 2200, True)
        assert a["unique_players"] == 1 and a["total_joins"] == 2
        assert a["peak_online"] == 2
        assert uptime_for([[1000, 1, 1], [1300, 0, 1]], 3600, 1300) == 50.0
        print("monitor self-test: OK")
        return 0

    config = read_json(CONFIG, {})
    if not isinstance(config, dict):
        raise SystemExit("config.json must contain an object")
    host = str(config.get("host") or "").strip()
    port = int(config.get("port") or 25565)
    if not host or not 1 <= port <= 65535:
        raise SystemExit("config.json has invalid host/port")

    OUT.mkdir(parents=True, exist_ok=True)
    old = read_json(OUT / "status.json", {})
    if not isinstance(old, dict):
        old = {}
    now = int(time.time())
    previous_time = int(old.get("generated", 0) or 0)
    previous_current = old.get("current") if isinstance(old.get("current"), dict) else {}
    online_before = previous_current.get("online")
    backup_ip = os.environ.get("BACKUP_IP", "").strip() or None

    primary: dict[str, Any] | None = None
    primary_error: str | None = None
    backup_result: dict[str, Any] | None = None
    backup_error: str | None = None
    try:
        primary = minecraft_status(host, port)
    except Exception as exc:
        primary_error = classify_error(exc)

    if primary is None and backup_ip:
        try:
            backup_result = minecraft_status(host, port, backup_ip)
        except Exception as exc:
            backup_error = classify_error(exc)

    api_result = None
    if primary is None and backup_result is None:
        try:
            api_result = mcsrvstat_fallback(host, port)
        except Exception as exc:
            print(f"mcsrvstat fallback unavailable: {classify_error(exc)}")
    active = primary or backup_result or api_result
    source = "tcp" if primary else "backup" if backup_result else "mcsrvstat.us" if api_result else "none"
    backup_meta = None
    if backup_ip:
        backup_meta = {"ok": bool(backup_result), "fail": bool(primary is None and backup_result is None),
                       "error": backup_error or primary_error}

    if active:
        response = active["response"]
        players = response.get("players") if isinstance(response.get("players"), dict) else {}
        sample_raw = players.get("sample")
        names = None if sample_raw is None else [
            str(p.get("name", "")).strip() if isinstance(p, dict) else str(p).strip()
            for p in sample_raw if p
        ]
        names = [n for n in names if n] if names is not None else None
        online = int(players.get("online", 0) or 0)
        maximum = int(players.get("max", 0) or 0)
        latency = float(active["ms"]) if active.get("ms") is not None else None
        if source == "tcp":
            state = "degraded" if latency is not None and latency >= 1500 else "up"
            error = "overload" if state == "degraded" else None
        elif source == "backup":
            state = "degraded"
            error = "domain_only"
        else:
            state = "up"
            error = None
        description = response.get("description", "")
        motd_clean = flatten_text(description)
        info = {
            "version": response.get("version", {}).get("name") if isinstance(response.get("version"), dict) else None,
            "protocol": response.get("version", {}).get("protocol") if isinstance(response.get("version"), dict) else None,
            "players_max": maximum,
            "players_online": online,
            "sample": names or [],
            "motd": [{"t": motd_clean}] if motd_clean else [],
            "motd_clean": motd_clean,
            "favicon": response.get("favicon"),
            "secure_chat": None,
            "previews_chat": None,
            "ip": active.get("ip") or (backup_ip if source == "backup" else None),
            "source": source
        }
        current_ok = 1
        current_ms = latency
        info_names = names
    else:
        state = "down"
        error = primary_error or backup_error or "unreachable"
        current_ok = 0
        current_ms = None
        info_names = None
        previous_info = old.get("info") if isinstance(old.get("info"), dict) else {}
        info = dict(previous_info)
        info["sample"] = []
        online = 0
        maximum = int(info.get("players_max", 0) or 0)

    samples = [s for s in old.get("samples", []) if isinstance(s, list) and s and now - int(s[0]) <= HISTORY_SECONDS]
    samples.append([now, current_ok, 1, current_ms, maximum, online])
    incidents, opened = update_incidents(
        old, state, now, error, current_ms, online_before, backup_meta
    )
    playtime = update_playtime(
        old.get("playtime", {}) if isinstance(old.get("playtime"), dict) else {},
        info_names, now, previous_time
    )
    extra_ports = parse_extra_ports(os.environ.get("EXTRA_PORTS", ""))
    open_extra = sum(1 for p in extra_ports if tcp_open(host, p))
    uptime = {
        "d1": uptime_for(samples, 86400, now),
        "d7": uptime_for(samples, 7 * 86400, now),
        "d14": uptime_for(samples, 14 * 86400, now)
    }
    latency_values = [float(s[3]) for s in samples if len(s) > 3 and s[3] is not None and now - int(s[0]) <= 7 * 86400]
    baseline = round(statistics.median(latency_values), 1) if latency_values else None

    analytics = update_player_analytics(
        old.get("player_analytics", {}) if isinstance(old.get("player_analytics"), dict) else {},
        playtime, online, now, info_names is not None
    )
    result = {
        "v": 3, "host": host, "port": port, "info": info,
        "player_analytics": analytics,
        "samples": samples, "incidents": incidents, "open": opened,
        "baseline_ms": baseline,
        "current": {
            "t": now, "state": state, "ok": current_ok, "n": 1,
            "ms": current_ms, "conn": current_ms, "online": online,
            "errs": error_counts(error), "monitor_issue": False, "source": source
        },
        "generated": now, "uptime": uptime, "playtime": playtime,
        "extra_ports": {"open": open_extra, "total": len(extra_ports)}
    }
    temp = OUT / "status.json.tmp"
    temp.write_text(json.dumps(result, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    temp.replace(OUT / "status.json")
    print(f"status: {state}; latency={current_ms}; online={online}; tracked={len(playtime)}; samples={len(samples)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
