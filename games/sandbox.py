"""2.5D 诸侯沙盘 — in-memory game state, ported from ~/Igh/server.py."""
import math
import random
import secrets
import threading

lock = threading.RLock()
players = {}
tokens = {}
event_logs = []
march_trails = []
event_seq = 0
day = 1

MAX_PLAYERS = 20
MAX_FIELD_LEN = 16

map_seed = None
_loaded = False


def ensure_loaded():
    """首次访问时从 PostgreSQL 恢复世界状态；无存档则生成新地图种子。"""
    global _loaded, map_seed, event_seq, day
    if _loaded:
        return
    _loaded = True
    try:
        from .models import SandboxState
        row = SandboxState.objects.order_by('id').first()
        d = row.data if row else {}
    except Exception:
        d = {}
    if d:
        players.update(d.get('players', {}))
        tokens.update(d.get('tokens', {}))
        event_logs.extend(d.get('event_logs', []))
        march_trails.extend(d.get('march_trails', []))
        event_seq = d.get('event_seq', 0)
        day = d.get('day', 1)
        map_seed = d.get('map_seed')
    if not map_seed:
        map_seed = secrets.randbelow(2**31 - 1) + 1
        save_state()


def save_state():
    """把世界状态（含地图种子）持久化到数据库。"""
    if not _loaded:
        return
    try:
        from .models import SandboxState
        row = SandboxState.objects.order_by('id').first() or SandboxState()
        row.data = {
            'players': players,
            'tokens': tokens,
            'event_logs': event_logs[-300:],
            'march_trails': march_trails,
            'event_seq': event_seq,
            'day': day,
            'map_seed': map_seed,
        }
        row.save()
    except Exception:
        pass

DEFAULT_CITY_NAMES = [
    "咸阳", "长安", "洛阳", "金陵", "邯郸", "成都",
    "邺城", "临淄", "宛城", "寿春", "襄阳", "建业",
]

PALETTE = [
    "#ef4444", "#3b82f6", "#10b981", "#f59e0b",
    "#a855f7", "#ec4899", "#06b6d4", "#84cc16",
]


def push_event(text, target="ALL"):
    global event_seq
    event_seq += 1
    event_logs.append({"id": event_seq, "target": target, "text": text})
    if len(event_logs) > 500:
        del event_logs[:200]


def push_march_trail(from_c, from_city, from_pos, to_c, to_city, to_pos, color):
    march_trails.append({
        "id": event_seq,
        "fromCountry": from_c,
        "fromCity": from_city,
        "fromX": from_pos["x"],
        "fromZ": from_pos["z"],
        "toCountry": to_c,
        "toCity": to_city,
        "toX": to_pos["x"],
        "toZ": to_pos["z"],
        "color": color,
        "day": day,
    })
    if len(march_trails) > 40:
        del march_trails[:15]


def reset_whole_game():
    global players, tokens, event_logs, march_trails, event_seq, day
    players = {}
    tokens = {}
    event_logs = []
    march_trails = []
    event_seq = 0
    day = 1
    push_event("🔄 整局已重置，请重新建国。", "ALL")


def calc_def_score(tp, is_capital):
    if tp["bing"] <= 0 or tp["liang"] <= 0:
        return 0.0
    supply_liang = min(tp["liang"], tp["bing"] * 5)
    city_factor = 0.75 if is_capital else 0.5
    return tp["bing"] * (supply_liang / 2.0) * city_factor


def check_next_day():
    global day
    active_players = [p for p in players.values() if not p.get("eliminated")]
    if not active_players:
        return
    if all(p["ready_next"] for p in active_players):
        day += 1
        for p in active_players:
            p["ready_next"] = False
            p["ap"] = 20
        push_event(f"🌅 进入第 {day} 天，行动点恢复至 20。", "ALL")


def suggest_city_name(country):
    used = set()
    for info in players.values():
        used.update(info.get("cities", []))
    for name in DEFAULT_CITY_NAMES:
        if name not in used:
            return name
    idx = 1
    while f"{country}城{idx}" in used:
        idx += 1
    return f"{country}城{idx}"


def alloc_city_pos(country, city_name, x=None, z=None):
    p = players[country]
    if x is not None and z is not None:
        pos = {"x": round(float(x), 2), "z": round(float(z), 2)}
        p["city_positions"][city_name] = pos
        return pos
    if city_name in p["city_positions"]:
        return p["city_positions"][city_name]
    c_idx = list(players.keys()).index(country) if country in players else 0
    angle = c_idx * 1.35 + len(p["city_positions"]) * 0.65
    radius = 5.5 + (len(p["city_positions"]) % 3) * 2.6
    pos = {
        "x": round(math.cos(angle) * radius, 2),
        "z": round(math.sin(angle) * radius, 2),
    }
    p["city_positions"][city_name] = pos
    return pos


def register(name, guohao, country, title):
    """Returns (ok, token)."""
    if not all([name, guohao, country, title]):
        return False, ""
    if any(len(s) > MAX_FIELD_LEN for s in (name, guohao, country, title)):
        return False, ""
    if country in players and not players[country].get("eliminated"):
        return False, ""
    if len([p for p in players.values() if not p.get("eliminated")]) >= MAX_PLAYERS:
        return False, ""
    color = PALETTE[len(players) % len(PALETTE)]
    players[country] = {
        "name": name, "guohao": guohao, "country": country, "title": title,
        "color": color, "capital": None, "cities": [], "city_positions": {},
        "bing": 6000, "sword": 7000, "horse": 6758,
        "gold": 100, "liang": 100000, "ap": 20, "ready_next": False, "eliminated": False,
    }
    tok = secrets.token_hex(16)
    tokens[tok] = country
    push_event(f"🎺 {name} 建立【{guohao}·{country}】。", "ALL")
    return True, tok


def action_build_city(country, city_name, x=None, z=None):
    p = players[country]
    if p.get("eliminated") or p["ready_next"] or p["ap"] < 1:
        push_event("❌ 当前无法建城（请检查行动点或今日状态）。", country)
        return
    clean_name = (city_name or "").strip()[:24] or suggest_city_name(country)
    all_existing = set()
    for info in players.values():
        all_existing.update(info.get("cities", []))
    if clean_name in all_existing:
        if clean_name in p["cities"]:
            push_event(f"❌ 已有【{clean_name}】。", country)
            return
        clean_name = f"{clean_name}·{country}"

    fx, fz = 0.0, 0.0
    if x is not None and z is not None:
        try:
            fx, fz = float(x), float(z)
        except (ValueError, TypeError):
            fx, fz = 0.0, 0.0
    r = math.hypot(fx, fz)
    if r > 60 and r > 0:
        fx, fz = fx / r * 60, fz / r * 60

    p["cities"].append(clean_name)
    alloc_city_pos(country, clean_name, fx, fz)
    p["ap"] -= 1
    push_event(f"🏰 建成【{clean_name}】（剩余行动点 {p['ap']}）。", country)


def action_set_capital(country, target_cap):
    p = players[country]
    target_cap = (target_cap or "").strip()
    if p.get("eliminated") or p["ready_next"] or p["ap"] < 1:
        push_event("❌ 当前无法定都/迁都。", country)
        return
    if target_cap not in p["cities"] or p["capital"] == target_cap:
        push_event("❌ 城池无效或已是都城。", country)
        return
    p["capital"] = target_cap
    p["ap"] -= 1
    push_event(f"👑 {p['guohao']}·{country} 定都【{target_cap}】！", "ALL")


def action_scout(country, target_c):
    p = players[country]
    target_c = (target_c or "").strip()
    if p.get("eliminated") or p["ready_next"] or p["ap"] < 1 or p["gold"] < 1:
        push_event("❌ 行动点或银两不足（需 1 行动点 + 1 两）。", country)
        return
    if target_c not in players or players[target_c].get("eliminated"):
        push_event("❌ 目标国家无效。", country)
        return
    p["gold"] -= 1
    p["ap"] -= 1
    tp = players[target_c]
    if random.random() < 0.10:
        push_event(f"🕵️ 探查【{target_c}】失败，耗费 1 两。", country)
    else:
        push_event(
            f"🕵️ 【{tp['guohao']}·{target_c}】都城：{tp['capital'] or '无'}｜城数：{len(tp['cities'])}｜兵：{tp['bing']:,}｜银：{tp['gold']:,}｜粮：{tp['liang']:,}",
            country,
        )


def action_buy_liang(country, amount):
    p = players[country]
    if p.get("eliminated") or p["ready_next"] or p["ap"] < 1:
        push_event("❌ 当前无法屯粮。", country)
        return
    if amount <= 0 or amount % 100 != 0 or amount > 1000000:
        push_event("❌ 购粮需为 100 的倍数（3 两/100 斤）。", country)
        return
    cost = (amount // 100) * 3
    if p["gold"] < cost:
        push_event(f"❌ 银两不足，需 {cost} 两。", country)
        return
    p["gold"] -= cost
    p["liang"] += amount
    p["ap"] -= 1
    push_event(f"🌾 购得 {amount:,} 斤粮草（耗 {cost} 两，余粮 {p['liang']:,}）。", country)


def action_buy_bing(country, amount):
    p = players[country]
    if p.get("eliminated") or p["ready_next"] or p["ap"] < 1:
        push_event("❌ 当前无法屯兵。", country)
        return
    if amount <= 0 or amount % 1000 != 0 or amount > 1000000:
        push_event("❌ 屯兵需为 1000 的倍数（3 两/1000 兵）。", country)
        return
    cost = (amount // 1000) * 3
    if p["gold"] < cost:
        push_event(f"❌ 银两不足，需 {cost} 两。", country)
        return
    p["gold"] -= cost
    p["bing"] += amount
    p["ap"] -= 1
    push_event(f"⚔️ 募得 {amount:,} 兵力（耗 {cost} 两，现有兵 {p['bing']:,}）。", country)


def action_attack(country, target_c, target_city, send_bing, send_liang):
    p = players[country]
    target_c = (target_c or "").strip()
    target_city = (target_city or "").strip()
    if p.get("eliminated") or p["ready_next"] or p["ap"] < 1:
        push_event("❌ 当前无法出兵。", country)
        return
    if target_c == country or target_c not in players or players[target_c].get("eliminated"):
        push_event("❌ 目标国家无效。", country)
        return
    tp = players[target_c]
    if target_city not in tp["cities"]:
        push_event("❌ 目标城池不存在。", country)
        return
    if send_bing <= 0 or send_liang <= 0 or p["bing"] < send_bing or p["liang"] < send_liang:
        push_event("❌ 兵力或粮草不足。", country)
        return

    src_city = p["capital"] or (p["cities"][0] if p["cities"] else None)
    src_pos = alloc_city_pos(country, src_city) if src_city else {"x": 0.0, "z": 0.0}
    dst_pos = dict(alloc_city_pos(target_c, target_city))

    p["ap"] -= 1
    p["liang"] -= send_liang
    is_cap = target_city == tp["capital"]
    atk_s = send_bing * (send_liang / 2.0)
    def_s = calc_def_score(tp, is_cap)

    push_event(f"⚔️ {p['guohao']}·{country} 出兵攻打 {target_c}【{target_city}】！", "ALL")
    push_march_trail(
        country, src_city or country, src_pos,
        target_c, target_city, dst_pos,
        p.get("color", "#3b82f6"),
    )

    if atk_s > def_s:
        p["bing"] = max(0, p["bing"] - int(send_bing * 0.1))
        if is_cap:
            seized = list(tp["cities"])
            for c in seized:
                if c not in p["cities"]:
                    p["cities"].append(c)
                if c in tp["city_positions"]:
                    p["city_positions"][c] = tp["city_positions"][c]
                else:
                    alloc_city_pos(country, c)
            p["gold"] += tp["gold"]
            p["liang"] += tp["liang"]
            tp.update({
                "gold": 0, "liang": 0, "bing": 0,
                "cities": [], "city_positions": {}, "capital": None,
                "eliminated": True, "ready_next": True,
            })
            push_event(f"🔥 {country} 攻破 {target_c} 都城【{target_city}】，{target_c} 灭国！", "ALL")
            check_next_day()
        else:
            loot_g = int(tp["gold"] * 0.3)
            loot_l = int(tp["liang"] * 0.3)
            tp["gold"] -= loot_g
            tp["liang"] -= loot_l
            tp["bing"] = max(0, tp["bing"] - int(tp["bing"] * 0.3))
            tp["cities"].remove(target_city)
            old_pos = tp["city_positions"].pop(target_city, None)
            if target_city not in p["cities"]:
                p["cities"].append(target_city)
            p["city_positions"][target_city] = old_pos or {"x": 0, "z": 0}
            p["gold"] += loot_g
            p["liang"] += loot_l
            push_event(f"🏆 {country} 攻下 {target_c} 的【{target_city}】！", "ALL")
    else:
        p["bing"] = max(0, p["bing"] - int(send_bing * 0.5))
        tp["bing"] = max(0, tp["bing"] - int(tp["bing"] * 0.1))
        push_event(f"🛡️ {target_c} 守住【{target_city}】，击退 {country}！", "ALL")


def action_next_day(country):
    p = players[country]
    if p.get("eliminated") or p["ready_next"]:
        return
    p["ready_next"] = True
    push_event(f"📢 {p['guohao']}·{country} 结束今天。", "ALL")
    check_next_day()


def build_scene_nodes():
    nodes = []
    for cname, info in players.items():
        if info.get("eliminated"):
            continue
        color = info.get("color", "#3b82f6")
        for city in info["cities"]:
            pos = alloc_city_pos(cname, city)
            nodes.append({
                "country": cname,
                "guohao": info["guohao"],
                "title": info["title"],
                "city": city,
                "isCapital": city == info["capital"],
                "bing": info["bing"],
                "color": color,
                "x": pos["x"],
                "z": pos["z"],
            })
    return nodes


def build_state_payload(tok):
    c = tokens.get(tok)
    if not tok or not c or c not in players:
        return {
            "ok": True,
            "registered": False,
            "day": day,
            "eventSeq": event_seq,
            "nodes": build_scene_nodes(),
            "trails": list(march_trails),
            "logs": [e for e in event_logs if e["target"] == "ALL"][-30:],
        }

    p = players[c]
    enemies = [
        {"country": oc, "guohao": info["guohao"], "cities": list(info["cities"])}
        for oc, info in players.items()
        if oc != c and not info.get("eliminated")
    ]
    return {
        "ok": True,
        "registered": True,
        "day": day,
        "eventSeq": event_seq,
        "me": {
            "country": c,
            "guohao": p["guohao"],
            "title": p["title"],
            "name": p["name"],
            "ap": p["ap"],
            "readyNext": bool(p["ready_next"]),
            "eliminated": bool(p.get("eliminated")),
            "capital": p["capital"] or "未定都",
            "bing": p["bing"],
            "gold": p["gold"],
            "liang": p["liang"],
        },
        "enemies": enemies,
        "nodes": build_scene_nodes(),
        "trails": list(march_trails),
        "logs": [e for e in event_logs if e["target"] == "ALL" or e["target"] == c][-30:],
    }
