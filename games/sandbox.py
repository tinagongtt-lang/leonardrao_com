"""2.5D 诸侯沙盘 — in-memory game state, ported from ~/Igh/server.py."""
import math
import os
import random
import secrets
import threading

lock = threading.RLock()
players = {}
tokens = {}
event_logs = []
march_trails = []
pending = []          # 延迟任务：建城/迁都/行军
bridges = []          # 桥梁：{id, x, z, country, name}
city_levels = {}      # 城名 -> 等级 1县城/2郡城/3王城（被占领后保留）
mines = []            # 矿队：{id,country,x,z,fromX,fromZ,miners,loot,phase,start,dur}
sieges = []           # 围城：{id,attacker,target_c,city,send_bing,send_liang,atk,start,end,last}
ally_offers = []      # 结盟请求：{from,to,ts}
truce_offers = []     # 停战请求：{from,to,ts,hours}
truces = []           # 生效停战：{a,b,until}
era = {"kind": "multi", "dynasty": None, "n": 0}   # 当前纪元
era_history = []      # 史书：[{day,kind,text,...}]
event_seq = 0
day = 1

MAX_PLAYERS = 20
MAX_FIELD_LEN = 16

# 延迟（秒）：建城/迁都/行军均按距离算，迁都车队比军队快（1.5x 速度），用于躲避斩首
MARCH_PER_UNIT = 3.0
MOVE_PER_UNIT = 1.5
BUILD_BASE = 20
BUILD_PER_UNIT = 2.0
MARCH_MIN, MARCH_MAX = 15, 300
MOVE_MIN, MOVE_MAX = 10, 200
BUILD_MIN, BUILD_MAX = 20, 120

# 地形/桥梁：1 世界单位 = 20 米；<0 米为水域，>=200 米为山地
METERS_PER_UNIT = 20.0
WATER_ELEV = 0.0
MOUNTAIN_ELEV = 200.0
BRIDGE_NEAR = 100.0      # 过河点 100x100 范围内可用已建桥
BRIDGE_SEC_PER_M = 0.5   # 逢水搭桥：每米 0.5 秒
MOUNTAIN_PER_UNIT = 3.0  # 翻山每里额外耗时
BRIDGE_GOLD = 30         # 提前造桥耗银
ENCOUNTER_UNITS = 100.0 / METERS_PER_UNIT  # 行军遭遇战触发距离（100 米）
CITY_BLOCK_UNITS = 30.0 / METERS_PER_UNIT  # 撞上敌城拦截距离（30 米）
CHASE_SPEED = 1.0 / MOVE_PER_UNIT          # 追捕速度 = 迁都车队同速（单位/秒）
MAX_BRIDGES = 200

# 战争迷雾：探索网格 6 世界单位（≈120m）；视野半径
EXPLORE_CELL = 6.0
VISION_CITY = 40.0       # 城池
VISION_CONVOY = 18.0     # 行军/迁都车队
VISION_BRIDGE = 8.0      # 桥梁

map_seed = None
_loaded = False
_exp_sig = {}            # tok -> 已推送的探索签名，避免每帧重发全量
online_channels = {}     # tok -> set(channel_name)：活跃的 WS 连接
last_seen = {}           # country -> 最后一次活跃时间戳
OFFLINE_GRACE = 30.0     # 断线宽限秒数，防瞬断被当成离线

# 城池等级：县城→郡城→王城；守军防御加成、升级成本（银两, 行动点, 秒）
LEVEL_NAMES = {1: "县城", 2: "郡城", 3: "王城"}
LEVEL_MULT = {1: 1.0, 2: 1.3, 3: 1.6}
UPGRADE_COST = {2: (200, 2, 60), 3: (500, 3, 120)}

# 挖矿：产出概率与售价（两/单位）；矿工去程速度同迁都车队
ORE_TYPES = ["stone", "copper", "silver", "gold", "diamond"]
ORE_NAMES = {"stone": "石头", "copper": "铜", "silver": "银", "gold": "金", "diamond": "钻石"}
ORE_ROLL = [("stone", 0.80), ("copper", 0.15), ("silver", 0.0299), ("gold", 0.02), ("diamond", 0.0001)]
ORE_PRICE = {"stone": 0.1, "copper": 0.5, "silver": 1, "gold": 10, "diamond": 100}
# 钱币：矿石即钱包——铜板(1)、银板(=2铜)、金板(=20铜)；石头/钻石是商品可卖
PLATE_VALUE = {"copper": 1, "silver": 2, "gold": 20}
MONEY_PLATES = ("copper", "silver", "gold")


def money_value(p):
    """钱包总面值（单位：铜板）。"""
    ore = p.get("ore", {})
    return sum(PLATE_VALUE[k] * ore.get(k, 0) for k in MONEY_PLATES)


def pay_money(p, amount):
    """从钱包扣 amount 铜板，自动找零（大面额破开返铜板）。成功返回 True。"""
    ore = p.setdefault("ore", {})
    if money_value(p) < amount:
        return False
    rem = int(amount)
    for k in MONEY_PLATES:                       # 小面额优先精确扣
        v = PLATE_VALUE[k]
        take = min(ore.get(k, 0), rem // v if v > 1 else rem)
        if take:
            ore[k] -= take
            rem -= take * v
    if rem > 0:                                   # 破开大面额找零
        for k in ("silver", "gold"):
            if ore.get(k, 0) > 0:
                ore[k] -= 1
                ore["copper"] = ore.get("copper", 0) + PLATE_VALUE[k] - rem
                rem = 0
                break
    for k in list(ore.keys()):
        if ore[k] <= 0:
            del ore[k]
    return rem == 0


def earn_money(p, amount):
    """进账：以铜板形式入账。"""
    ore = p.setdefault("ore", {})
    ore["copper"] = ore.get("copper", 0) + int(amount)


# 矿料兑换（双向）：2 铜 ⇄ 1 银，10 银 ⇄ 1 金
ORE_EXCHANGE = {
    "cu2ag": (("copper", 2), ("silver", 1)),
    "ag2cu": (("silver", 1), ("copper", 2)),
    "ag2au": (("silver", 10), ("gold", 1)),
    "au2ag": (("gold", 1), ("silver", 10)),
}
MINE_WORK_SECS = 90       # 驻扎采矿时长
MINE_LOOT_CAP = 1000      # 单次采矿矿石总量上限，采满提前返程
MINE_ROLL_SECS = 4        # 每个矿工每 4 秒产 1 单位
MINE_MAX_PER_COUNTRY = 3
MINE_MOUNTAIN_MULT = 2    # 山地（≥100m）产量翻倍

# 围城战：攻都城先围城 SIEGE_SECS 秒；攻方强度持续衰减，守方可突围/增援
SIEGE_SECS = 75.0
SIEGE_ATK_BLEED = 0.003   # 围攻方每秒自损 0.3%
SIEGE_DEF_PRESS = 0.004   # 守防每秒对围攻强度的削減系数
BREAKOUT_POWER = 0.6      # 突围减围攻强度的折算系数

# 武器等级：Lv -> (名称, 攻击力倍率, 单价铜板/兵)
WEAPONS = {
    1: ("铁剑", 1.00, 0.1),
    2: ("钢剑", 1.08, 0.3),
    3: ("火枪", 1.20, 0.7),
    4: ("小炮", 1.40, 0.9),
    5: ("大炮", 1.50, 1.1),
    6: ("宝刀", 1.70, 1.7),
}
WEAPON_MAX = 6

# 细节玩法
NEWBIE_SECS = 600         # 新手保护期：建国 10 分钟不可被攻击/劫掠
CITY_INCOME_BASE = 600    # 每日每城基础产粮，按地形与城级缩放
GAME_DAY_SECS = 600.0     # 1 游戏天 = 现实 10 分钟（1 游戏时 = 25 秒），连续走钟
day0 = 0.0                # 纪元起点时间戳（持久化）；day = (now-day0)/GAME_DAY_SECS + 1


def wpn(p):
    return WEAPONS.get(p.get("weapon", 1), WEAPONS[1])


def touch_online(tok, ch):
    """WS 活跃：登记连接并刷新该国在线时间。"""
    if not tok:
        return
    online_channels.setdefault(tok, set()).add(ch)
    c = tokens.get(tok)
    if c:
        last_seen[c] = _now()


def drop_channel(tok, ch):
    """WS 断开：移除连接；断线时刻计入宽限期。"""
    s = online_channels.get(tok)
    if s is not None:
        s.discard(ch)
        if not s:
            online_channels.pop(tok, None)
    c = tokens.get(tok)
    if c:
        last_seen[c] = _now()


def is_online(country):
    """有活跃连接，或断线未超宽限期 → 视为在线。已禅让国恒为离线。"""
    if players.get(country, {}).get("abdicated"):
        return False
    if any(tokens.get(t) == country for t, chs in online_channels.items() if chs):
        return True
    return _now() - last_seen.get(country, 0) < OFFLINE_GRACE


def newbie_left(c):
    """新手保护剩余秒数（>0 则不可被攻击/劫掠）。"""
    cr = players.get(c, {}).get("created", 0)
    return max(0, int(NEWBIE_SECS - (_now() - cr)))


def allied(a, b):
    return b in players.get(a, {}).get("allies", [])


def truced(a, b):
    return any(t["until"] > _now() and
               {t["a"], t["b"]} == {a, b} for t in truces)


def protected_from(a, b):
    """a 不能对 b 发起敌对行动：同盟或停战期内。返回原因或 None。"""
    if allied(a, b):
        return "同盟"
    if truced(a, b):
        return "停战期"
    return None


def _drop_diplomacy(c):
    """灭国/重开时清理外交关系。"""
    for q in players.values():
        if c in q.get("allies", []):
            q["allies"].remove(c)
    ally_offers[:] = [o for o in ally_offers if c not in (o["from"], o["to"])]
    truce_offers[:] = [o for o in truce_offers if c not in (o["from"], o["to"])]
    truces[:] = [t for t in truces if c not in (t["a"], t["b"])]


def _eliminate_country(c, note=""):
    """整国灭亡：清空城池/资源/任务/外交（无人继位、追捕斩首都走这里）。"""
    tp = players.get(c)
    if not tp or tp.get("eliminated"):
        return
    tp.update({
        "ore": {}, "liang": 0, "bing": 0,
        "cities": [], "city_positions": {}, "capital": None, "granary": None,
        "eliminated": True, "abdicated": False, "heir": None,
        "exp_gen": tp.get("exp_gen", 0) + 1,
    })
    pending[:] = [t for t in pending if t["country"] != c]
    sieges[:] = [s for s in sieges if s["target_c"] != c and s["attacker"] != c]
    mines[:] = [m for m in mines if m["country"] != c]
    _drop_diplomacy(c)
    tp["allies"] = []
    push_event(f"💀 【{tp['guohao']}·{c}】灭亡！{note}", "ALL")
    update_era()


# ===== 程序化地形（与前端 sandbox.html 同一噪声的 Python 移植）=====

def _i32(v):
    v &= 0xFFFFFFFF
    return v - 4294967296 if v >= 2147483648 else v


def _hash2i(ix, iz):
    hh = _i32(ix * 374761393 + iz * 668265263 + _i32(map_seed or 0))
    hh = _i32((hh ^ ((hh & 0xFFFFFFFF) >> 13)) * 1274126177)
    hh = _i32(hh ^ ((hh & 0xFFFFFFFF) >> 16))
    return (hh & 0xFFFFFFFF) / 4294967296.0


def _vnoise(x, z):
    ix, iz = math.floor(x), math.floor(z)
    fx, fz = x - ix, z - iz
    a = _hash2i(ix, iz)
    b = _hash2i(ix + 1, iz)
    c = _hash2i(ix, iz + 1)
    d = _hash2i(ix + 1, iz + 1)
    ux = fx * fx * (3 - 2 * fx)
    uz = fz * fz * (3 - 2 * fz)
    return a + (b - a) * ux + (c - a) * uz + (a - b - c + d) * ux * uz


def _fbm(x, z):
    return (_vnoise(x * 0.045, z * 0.045) * 0.55
            + _vnoise(x * 0.11 + 37, z * 0.11 + 17) * 0.28
            + _vnoise(x * 0.26 + 91, z * 0.26 + 53) * 0.17)


def _flat_points():
    """城池/在建工地周围地形被压平 — 与前端一致。"""
    pts = []
    for info in players.values():
        pts.extend(info.get("city_positions", {}).values())
    for t in pending:
        if t["kind"] == "build_city":
            pts.append({"x": t["data"]["x"], "z": t["data"]["z"]})
    return pts


def _elev_at(x, z, flat):
    e = _fbm(x, z) * 330 - 55
    rv = abs(_fbm(x * 0.55 + 123, z * 0.55 - 77) - 0.5)
    if rv < 0.05:
        t = 1 - rv / 0.05
        e = e * (1 - t) + (-30) * t
    rv2 = abs(_vnoise(x * 0.35 + 55, z * 0.35 + 21) - 0.5)
    if rv2 < 0.012 and e > 0:
        t = 1 - rv2 / 0.012
        e = e * (1 - t) + (-8) * t
    for n in flat:
        dx, dz = x - n["x"], z - n["z"]
        d2 = dx * dx + dz * dz
        if d2 < 20:
            t = min(1.0, math.sqrt(d2) / 4.5)
            s = t * t * (3 - 2 * t)
            e = e * s + 15 * (1 - s)
    return e


def _crossings_on_leg(fx, fz, tx, tz, flat):
    """直线段上的水域/山地穿越段：[{kind, mx, mz, length(单位)}, ...]"""
    dist = math.hypot(tx - fx, tz - fz)
    if dist <= 0:
        return []
    n = max(8, min(400, int(dist / 0.5)))
    runs = []
    cur_kind, i0 = None, 0
    for i in range(n + 1):
        t = i / n
        e = _elev_at(fx + (tx - fx) * t, fz + (tz - fz) * t, flat)
        kind = "water" if e < WATER_ELEV else ("mountain" if e >= MOUNTAIN_ELEV else None)
        if kind != cur_kind:
            if cur_kind:
                runs.append((cur_kind, i0, i - 1))
            cur_kind, i0 = kind, i
    if cur_kind:
        runs.append((cur_kind, i0, n))
    out = []
    for kind, a, b in runs:
        t0, t1 = a / n, b / n
        out.append({
            "kind": kind,
            "mx": fx + (tx - fx) * (t0 + t1) / 2,
            "mz": fz + (tz - fz) * (t0 + t1) / 2,
            "x0": fx + (tx - fx) * t0, "z0": fz + (tz - fz) * t0,
            "x1": fx + (tx - fx) * t1, "z1": fz + (tz - fz) * t1,
            "len": dist * (t1 - t0),
        })
    return out


def _to_land_towards(x, z, tx, tz, flat):
    """从水上的点朝目标方向走，踏上第一块陆地即返回。"""
    dx, dz = tx - x, tz - z
    n = math.hypot(dx, dz)
    if n <= 0:
        return x, z
    dx, dz = dx / n, dz / n
    d = 0.25
    while d <= n + 2.0:
        if _elev_at(x + dx * d, z + dz * d, flat) >= WATER_ELEV:
            return x + dx * d, z + dz * d
        d += 0.25
    return x, z


def _find_bridge(x, z):
    """过河点 100x100 范围内的最近桥梁。"""
    best, bd = None, BRIDGE_NEAR
    for b in bridges:
        if abs(b["x"] - x) > BRIDGE_NEAR or abs(b["z"] - z) > BRIDGE_NEAR:
            continue
        d = math.hypot(b["x"] - x, b["z"] - z)
        if d <= bd:
            best, bd = b, d
    return best


def _water_extent(x, z, dx, dz, flat):
    """沿方向 (dx,dz) 从该点向两侧实测水域宽度（世界单位），不在水上返回 0。"""
    if _elev_at(x, z, flat) >= WATER_ELEV:
        return 0.0
    total = 0.0
    for sign in (-1, 1):
        d = 0.0
        while d < 8.0:
            d += 0.25
            if _elev_at(x + dx * d * sign, z + dz * d * sign, flat) >= WATER_ELEV:
                break
        total += d
    return total


def analyze_route(fx, fz, tx, tz, use_bridges=True, builder=None):
    """分析行军/迁都路线：逐段分析，过河绕行已建桥或现场搭桥，翻山加时。

    腿队列迭代：每段若无可用桥则定案（水段搭桥、山地加时）；
    有可用桥则拆成 上桥前→桥面→下桥后 三条腿继续分析，
    保证绕行后仍然避开其余水域。
    返回 {path, dist, bridge_secs, mountain_len, used, built, planned}
    planned：部队要搭的桥（带抵达时刻比例），军队到了过河点才落图。
    """
    flat = _flat_points()
    bridge_secs = 0.0
    mountain_len = 0.0
    used, built, planned = [], [], []
    used_ids = set()
    entries = []  # (计划桥, 入水口点)
    legs = [(fx, fz, tx, tz, False)]  # (ax,az,bx,bz,是否桥面段)
    path = [{"x": round(fx, 2), "z": round(fz, 2)}]
    guard = 0
    while legs and guard < 80:
        guard += 1
        ax, az, bx, bz, on_bridge = legs.pop(0)
        segs = [] if on_bridge else _crossings_on_leg(ax, az, bx, bz, flat)
        waters = [s for s in segs if s["kind"] == "water" and s["len"] > 0.3]

        chosen = None
        if use_bridges and waters:
            cand = []
            for s in waters:
                b = _find_bridge(s["mx"], s["mz"])
                if b and b["id"] not in used_ids:
                    cand.append((math.hypot(s["mx"] - ax, s["mz"] - az), s, b))
            if cand:
                cand.sort(key=lambda x: x[0])
                _, chosen, br = cand[0]
        if chosen:
            used.append(br)
            used_ids.add(br["id"])
            bd = br.get("dir") or [1, 0]
            bs = br.get("span") or 1.4
            eA = {"x": round(br["x"] - bd[0] * bs, 2), "z": round(br["z"] - bd[1] * bs, 2)}
            eB = {"x": round(br["x"] + bd[0] * bs, 2), "z": round(br["z"] + bd[1] * bs, 2)}
            if math.hypot(eB["x"] - ax, eB["z"] - az) < math.hypot(eA["x"] - ax, eA["z"] - az):
                eA, eB = eB, eA
            legs.insert(0, (eB["x"], eB["z"], bx, bz, False))
            legs.insert(0, (eA["x"], eA["z"], eB["x"], eB["z"], True))
            legs.insert(0, (ax, az, eA["x"], eA["z"], False))
            continue

        # 定案此段：山地加时，水段搭桥 + 经由点出入水口
        mountain_len += sum(s["len"] for s in segs if s["kind"] == "mountain")
        ldx, ldz = bx - ax, bz - az
        nl = math.hypot(ldx, ldz) or 1
        lux, luz = ldx / nl, ldz / nl
        for s in waters:
            ex0, ez0 = _to_land_towards(s["x0"], s["z0"], s["x0"] - lux * 10, s["z0"] - luz * 10, flat)
            ex1, ez1 = _to_land_towards(s["x1"], s["z1"], s["x1"] + lux * 10, s["z1"] + luz * 10, flat)
            bridge_secs += s["len"] * METERS_PER_UNIT * BRIDGE_SEC_PER_M
            entry = {"x": round(ex0, 2), "z": round(ez0, 2)}
            exit_ = {"x": round(ex1, 2), "z": round(ez1, 2)}
            if builder:
                cx, cz = (ex0 + ex1) / 2, (ez0 + ez1) / 2
                nb = {
                    "id": secrets.token_hex(5), "x": round(cx, 2), "z": round(cz, 2),
                    "dir": [round(lux, 4), round(luz, 4)],
                    "span": round(max(0.6, math.hypot(ex1 - ex0, ez1 - ez0) / 2 + 0.15), 2),
                    "country": builder, "name": "行军桥",
                }
                planned.append(nb)
                built.append(nb)
                entries.append((nb, entry))
            for v in (entry, exit_):
                last = path[-1]
                if math.hypot(v["x"] - last["x"], v["z"] - last["z"]) > 0.3:
                    path.append(v)
        last = path[-1]
        if math.hypot(bx - last["x"], bz - last["z"]) > 0.3:
            path.append({"x": round(bx, 2), "z": round(bz, 2)})

    if math.hypot(path[-1]["x"] - tx, path[-1]["z"] - tz) > 0.3:
        path.append({"x": round(tx, 2), "z": round(tz, 2)})
    dist = 0.0
    cum = [0.0]
    for i in range(1, len(path)):
        dist += math.hypot(path[i]["x"] - path[i - 1]["x"], path[i]["z"] - path[i - 1]["z"])
        cum.append(dist)
    # 计划桥抵达时刻比例 = 沿最终路径走到入水口的比例
    for nb, entry in entries:
        bi, bd_ = 0, None
        for i, p in enumerate(path):
            dd = math.hypot(p["x"] - entry["x"], p["z"] - entry["z"])
            if bd_ is None or dd < bd_:
                bd_, bi = dd, i
        nb["frac"] = (cum[bi] / dist) if dist > 0 else 1.0
    return {
        "path": path, "dist": dist,
        "bridge_secs": bridge_secs, "mountain_len": mountain_len,
        "used": used, "built": built, "planned": planned,
    }


def ensure_loaded():
    """首次访问时从 PostgreSQL 恢复世界状态；无存档则生成新地图种子。"""
    global _loaded, map_seed, event_seq, day, day0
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
        pending.extend(d.get('pending', []))
        bridges.extend(d.get('bridges', []))
        city_levels.update(d.get('city_levels', {}))
        mines.extend(d.get('mines', []))
        sieges.extend(d.get('sieges', []))
        ally_offers.extend(d.get('ally_offers', []))
        truce_offers.extend(d.get('truce_offers', []))
        truces.extend(d.get('truces', []))
        era.update(d.get('era', {}))
        era_history.extend(d.get('era_history', []))
        day0 = d.get('day0') or (_now() - (d.get('day', 1) - 1) * GAME_DAY_SECS)
        event_seq = d.get('event_seq', 0)
        day = d.get('day', 1)
        map_seed = d.get('map_seed')
    if not map_seed:
        map_seed = secrets.randbelow(2**31 - 1) + 1
        save_state()
    _start_ticker()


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
            'pending': pending,
            'bridges': bridges,
            'city_levels': city_levels,
            'mines': mines,
            'sieges': sieges,
            'ally_offers': ally_offers,
            'truce_offers': truce_offers,
            'truces': truces,
            'era': era,
            'era_history': era_history[-200:],
            'day0': day0,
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


def push_march_trail(from_c, from_city, from_pos, to_c, to_city, to_pos, color, dur=0, via=None):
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
        "via": via or [],
        "color": color,
        "day": day,
        "start": _now(),
        "dur": dur,
    })
    if len(march_trails) > 40:
        del march_trails[:15]


def reset_whole_game():
    global players, tokens, event_logs, march_trails, pending, bridges, city_levels, mines, sieges
    global ally_offers, truce_offers, truces, era, era_history, event_seq, day, day0
    players = {}
    tokens = {}
    event_logs = []
    march_trails = []
    pending = []
    bridges = []
    city_levels = {}
    mines = []
    sieges = []
    ally_offers = []
    truce_offers = []
    truces = []
    era = {"kind": "multi", "dynasty": None, "n": 0}
    era_history = []
    event_seq = 0
    day = 1
    day0 = _now()
    push_event("🔄 整局已重置，请重新建国。", "ALL")


# ===== 延迟任务 =====

def _deploy_version():
    """部署版本号：git 短 sha 或代码文件最新 mtime；发布即变，客户端据此自动刷新。"""
    import glob as _glob
    import subprocess as _sp
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        sha = _sp.check_output(['git', 'rev-parse', '--short', 'HEAD'],
                               cwd=base, stderr=_sp.DEVNULL, timeout=3).decode().strip()
        if sha:
            return sha
    except Exception:
        pass
    try:
        return str(int(max(os.path.getmtime(f)
                           for f in _glob.glob(os.path.join(os.path.dirname(__file__), '*.py')))))
    except Exception:
        return '0'


DEPLOY_V = _deploy_version()


def _now():
    import time
    return time.time()


def schedule(kind, country, seconds, data):
    pending.append({
        "id": secrets.token_hex(6),
        "kind": kind,
        "country": country,
        "start": _now(),
        "finish": _now() + seconds,
        "data": data,
    })


def _resolve_task(t):
    """到期结算一个延迟任务。"""
    kind = t["kind"]
    c = t["country"]
    d = t["data"]
    # 任务完成：途中要搭的桥全部落成
    for b in (d.get("planned_bridges") or []):
        b.pop("reveal_at", None)
        b.pop("frac", None)
        if len(bridges) < MAX_BRIDGES:
            bridges.append(b)
    d.pop("planned_bridges", None)
    p = players.get(c)
    if not p or p.get("eliminated"):
        return

    if kind == "build_city":
        name = d["city"]
        all_existing = set()
        for info in players.values():
            all_existing.update(info.get("cities", []))
        if name in all_existing:
            name = f"{name}·{c}"
        p["cities"].append(name)
        p["city_positions"][name] = {"x": d["x"], "z": d["z"]}
        city_levels.setdefault(name, 1)
        if not p.get("granary"):
            p["granary"] = name
        push_event(f"🏰 【{name}】建成（{c}）。", "ALL")

    elif kind == "upgrade_city":
        city = d["city"]
        if city in p["cities"]:
            city_levels[city] = d["level"]
            push_event(f"🏯 {c} 的【{city}】升格为{LEVEL_NAMES[d['level']]}！", "ALL")
        else:
            push_event(f"❌ {c} 的【{city}】已失守，升级中止。", c)

    elif kind == "move_capital":
        target = d["target"]
        if target in p["cities"]:
            p["capital"] = target
            push_event(f"👑 {p['guohao']}·{c} 迁都至【{target}】！", "ALL")
        else:
            push_event(f"❌ {c} 迁都失败：【{target}】已失守。", c)

    elif kind == "march":
        _resolve_march_leg(t, p)

    elif kind == "chase":
        # 追捕任务超时/目标没了（update_chases 已处理追上/追丢）→ 剩余部队回城
        p["bing"] += d.get("send_bing", 0)
        p["liang"] += d.get("send_liang", 0)
        push_event(f"🏇 {p['guohao']}·{c} 的追捕军未能截获目标，撤回都城。", "ALL")


def _schedule_march_leg(p, c, send_bing, send_liang, fx, fz, stop, rest, avoid, joint, use_bridges):
    """排一段行军腿：途经点/城池按顺序逐个走。"""
    route = analyze_route(fx, fz, stop["x"], stop["z"], use_bridges=use_bridges, builder=c)
    secs = route["dist"] * MARCH_PER_UNIT + route["bridge_secs"] + route["mountain_len"] * MOUNTAIN_PER_UNIT
    secs = max(MARCH_MIN, min(MARCH_MAX, secs))
    now = _now()
    for pb_ in route["planned"]:
        pb_["reveal_at"] = now + secs * pb_.get("frac", 1.0)
    schedule("march", c, secs, {
        "target_c": stop.get("c"), "target_city": stop.get("city"),
        "send_bing": send_bing, "send_liang": send_liang,
        "joint": joint, "avoid": bool(avoid), "use_bridges": use_bridges,
        "fromX": fx, "fromZ": fz, "toX": stop["x"], "toZ": stop["z"],
        "via": route["path"][1:-1], "planned_bridges": route["planned"],
        "route": rest,
    })
    tgt = f"{stop.get('c')}【{stop.get('city')}】" if stop.get("city") else f"({stop['x']:.0f},{stop['z']:.0f})"
    push_event(
        f"⚔️ {p['guohao']}·{c} 进军 {tgt}，行程 {route['dist']:.0f} 里"
        f"{_route_note(route)}，约 {secs:.0f} 秒后抵达。", "ALL")
    push_march_trail(c, p.get("capital") or c, {"x": fx, "z": fz},
                     stop.get("c") or c, stop.get("city") or "途经点", stop,
                     p.get("color", "#3b82f6"), secs, via=route["path"][1:-1])


def _resolve_march_leg(t, p):
    """行军抵达当前途经点：有城则战，胜/空点继续下一站。"""
    c, d = t["country"], t["data"]
    survived = True
    if d.get("target_c") and d.get("target_city"):
        survived = _march_battle(c, p, d, d["target_c"], d["target_city"])
    rest = d.get("route") or []
    if survived and rest and not p.get("eliminated"):
        _schedule_march_leg(p, c, d["send_bing"], d["send_liang"],
                            d["toX"], d["toZ"], rest[0], rest[1:],
                            d.get("avoid"), d.get("joint"), d.get("use_bridges", True))


def _march_battle(c, p, d, tc, target_city):
    """单城攻防结算。返回 True=部队存活可继续行军，False=终止（围城/战败/驰援）。"""
    tp = players.get(tc)
    if not tp or tp.get("eliminated"):
        push_event(f"⚔️ {p['guohao']}·{c} 的部队抵达时 {tc} 已不复存在，继续赶路。", "ALL")
        return True
    if target_city not in tp["cities"]:
        push_event(f"⚔️ {p['guohao']}·{c} 的部队扑空：【{target_city}】已易主，继续赶路。", "ALL")
        return True
    send_bing, send_liang = d["send_bing"], d["send_liang"]
    # 关键：是否都城按「兵到时」判定；迁都途中王都在路上，斩首无效
    cap_on_road = any(t2["kind"] == "move_capital" and t2["country"] == tc for t2 in pending)
    is_cap = target_city == tp["capital"] and not cap_on_road
    atk_s = send_bing * (send_liang / 2.0) * wpn(p)[1]
    def_s = calc_def_score(tp, is_cap, city_levels.get(target_city, 1))
    if cap_on_road and target_city == tp["capital"]:
        push_event(f"🏃 {tc} 都城正在迁移路上，{p['guohao']}·{c} 未能直取王都！", "ALL")
    push_event(f"⚔️ {p['guohao']}·{c} 的部队抵达 {tc}【{target_city}】，开战！", "ALL")

    # 该城正被围攻 → 攻城方援军加入围攻
    sg = next((s for s in sieges if s["target_c"] == tc and s["city"] == target_city), None)
    if sg and sg["attacker"] != c:
        if allied(c, tc) or truced(c, tc):
            # 同盟/停战国派兵抵达 → 驰援守方，削弱围攻
            sg["atk"] -= atk_s
            push_event(f"🤝 {p['guohao']}·{c} 驰援 {tc}！【{target_city}】围攻强度被削弱。", "ALL")
            if sg["atk"] <= 0:
                sieges.remove(sg)
                push_event(f"🛡️ {c} 援军击溃了 {sg['attacker']} 的包围圈，{tc} 解围！", "ALL")
        else:
            sg["atk"] += atk_s
            push_event(f"🏰 {p['guohao']}·{c} 加入对【{target_city}】的围攻，攻城强度提升！", "ALL")
        return False
    if is_cap:
        # 围城战：都城不再一战定胜负——围攻持续消耗，守方可突围/增援
        sieges.append({
            "id": secrets.token_hex(5), "attacker": c, "target_c": tc,
            "city": target_city, "send_bing": send_bing, "send_liang": send_liang,
            "atk": atk_s, "start": _now(), "end": _now() + SIEGE_SECS,
            "last": _now(),
        })
        push_event(
            f"🏰 {p['guohao']}·{c} 围攻 {tc} 都城【{target_city}】！"
            f"{SIEGE_SECS:.0f} 秒内守防崩溃则破城——守方还可突围、增援或迁都。", "ALL")
        return False

    if atk_s > def_s:
        p["bing"] = max(0, p["bing"] - int(send_bing * 0.1))
        # 逐个击破：部队折损后带着余粮继续下一程
        d["send_bing"] = int(send_bing * 0.9)
        d["send_liang"] = int(send_liang * 0.9)
        _capture_city(c, tc, target_city, is_cap)
        return True
    # 败方不能继续按原计划行军
    p["bing"] = max(0, p["bing"] - int(send_bing * 0.5))
    tp["bing"] = max(0, tp["bing"] - int(tp["bing"] * 0.1))
    push_event(f"🛡️ {tc} 守住【{target_city}】，击退 {c}！败军溃散，行程终止。", "ALL")
    return False


def _armed_pos(t, now):
    """武装单位当前位置：追捕军走 cx/cz，其余沿 via 折线插值。"""
    if t["kind"] == "chase":
        return t["data"]["cx"], t["data"]["cz"]
    return _task_pos(t, now)


def update_encounters(now):
    """行军遭遇战：100 米内的敌军自动开战（避战旗除外），败者行程终止。"""
    changed = 0
    armed = [t for t in pending
             if t["kind"] in ("march", "chase") and not t["data"].get("avoid")]
    for i in range(len(armed)):
        for j in range(i + 1, len(armed)):
            ta, tb = armed[i], armed[j]
            ca, cb = ta["country"], tb["country"]
            if ca == cb or protected_from(ca, cb):
                continue
            pa, pb = players.get(ca), players.get(cb)
            if not pa or not pb or pa.get("eliminated") or pb.get("eliminated"):
                continue
            ax, az = _armed_pos(ta, now)
            bx, bz = _armed_pos(tb, now)
            if math.hypot(ax - bx, az - bz) > ENCOUNTER_UNITS:
                continue
            da, db = ta["data"], tb["data"]
            sa = da["send_bing"] * (da["send_liang"] / 2.0) * wpn(pa)[1]
            sb = db["send_bing"] * (db["send_liang"] / 2.0) * wpn(pb)[1]
            if sa == sb:
                sa += 1
            win_t, lose_t = (ta, tb) if sa > sb else (tb, ta)
            win_p, lose_p = (pa, pb) if sa > sb else (pb, pa)
            wd, ld = win_t["data"], lose_t["data"]
            lose_p["bing"] = max(0, lose_p["bing"] - int(ld["send_bing"] * 0.5))
            win_p["bing"] = max(0, win_p["bing"] - int(wd["send_bing"] * 0.2))
            wd["send_bing"] = int(wd["send_bing"] * 0.8)
            wd["send_liang"] = int(wd["send_liang"] * 0.8)
            if lose_t in pending:
                pending.remove(lose_t)
            push_event(
                f"⚔️ 遭遇战！{win_t['country']} 与 {lose_t['country']} 的部队狭路相逢——"
                f"{lose_t['country']} 溃败撤退，{win_t['country']} 折损后继续行军！", "ALL")
            changed += 1
            break
        else:
            continue
        break
    return changed


def update_city_blocks(now):
    """行军/追捕途中撞上敌城（100米内）必须先击破才能继续前进。"""
    changed = 0
    for t in list(pending):
        if t["kind"] not in ("march", "chase"):
            continue
        c, d = t["country"], t["data"]
        p = players.get(c)
        if not p or p.get("eliminated"):
            continue
        px, pz = _armed_pos(t, now)
        # 找 100 米内的敌对城池（同盟/停战国不算）
        hit = None
        for oc, op in players.items():
            if oc == c or op.get("eliminated") or protected_from(c, oc):
                continue
            for city, pos in op["city_positions"].items():
                if math.hypot(pos["x"] - px, pos["z"] - pz) <= CITY_BLOCK_UNITS:
                    hit = (oc, city)
                    break
            if hit:
                break
        if not hit:
            continue
        oc, city = hit
        push_event(
            f"🚧 {p['guohao']}·{c} 的行军撞上 {oc} 的【{city}】，必须先击破才能通过！", "ALL")
        if t["kind"] == "chase":
            # 追捕军被敌城拦下：打赢拆城继续追，打输撤退
            tp = players[oc]
            atk_s = d["send_bing"] * (d["send_liang"] / 2.0) * wpn(p)[1]
            def_s = calc_def_score(tp, city == tp.get("capital"), city_levels.get(city, 1))
            if atk_s > def_s:
                d["send_bing"] = int(d["send_bing"] * 0.9)
                d["send_liang"] = int(d["send_liang"] * 0.9)
                _capture_city(c, oc, city, False)
            else:
                if t in pending:
                    pending.remove(t)
                # 追捕战败：一半阵亡，残兵撤回
                p["bing"] += int(d["send_bing"] * 0.5)
                p["liang"] += int(d["send_liang"] * 0.5)
                tp["bing"] = max(0, tp["bing"] - int(tp["bing"] * 0.1))
                push_event(f"🛡️ {oc}【{city}】拦下 {c} 的追捕军，残部撤回。", "ALL")
        else:
            survived = _march_battle(c, p, d, oc, city)
            if not survived:
                if t in pending:
                    pending.remove(t)
        changed += 1
    return changed


def update_chases(now):
    """追捕迁都队：每 tick 朝车队当前位置行军（走桥不飞水），追上则打首都。"""
    changed = 0
    for t in list(pending):
        if t["kind"] != "chase":
            continue
        c, d = t["country"], t["data"]
        p = players.get(c)
        tgt = next((x for x in pending
                    if x["id"] == d.get("target_task") and x["kind"] == "move_capital"), None)
        if not p or p.get("eliminated") or not tgt:
            if t in pending:
                pending.remove(t)
            if p and not p.get("eliminated"):
                p["bing"] += d["send_bing"]
                p["liang"] += d["send_liang"]
                push_event(f"🏇 {p['guohao']}·{c} 的追捕军失去目标，撤回都城。", "ALL")
            changed += 1
            continue
        tp = players.get(tgt["country"])
        tx, tz = _task_pos(tgt, now)
        if math.hypot(tx - d["cx"], tz - d["cz"]) <= ENCOUNTER_UNITS:
            # 追上了：按打首都逻辑结算斩首
            pending.remove(t)
            pending.remove(tgt)
            atk_s = d["send_bing"] * (d["send_liang"] / 2.0) * wpn(p)[1]
            def_s = calc_def_score(tp, True, 2)
            if atk_s > def_s:
                push_event(f"🏇 {p['guohao']}·{c} 追上 {tgt['country']} 迁都队，斩首成功！", "ALL")
                _capture_city(c, tgt["country"], tp["capital"], True, extra_bing=d["send_bing"])
            else:
                # 斩首失败：一半阵亡，残兵撤回
                p["bing"] += int(d["send_bing"] * 0.5)
                p["liang"] += int(d["send_liang"] * 0.5)
                push_event(f"🛡️ {tgt['country']} 迁都卫队击退 {c} 的追捕军，残部撤回。", "ALL")
            changed += 1
            continue
        # 朝目标当前位置行军一步（途经桥，不能飞水面）
        step = CHASE_SPEED * max(0.0, now - d.get("last", now))
        d["last"] = now
        route = analyze_route(d["cx"], d["cz"], tx, tz, use_bridges=True)
        pts = route["path"]
        rem = step
        for i in range(1, len(pts)):
            seg = math.hypot(pts[i]["x"] - d["cx"], pts[i]["z"] - d["cz"])
            if rem <= seg or i == len(pts) - 1:
                if seg > 0:
                    f_ = min(1.0, rem / seg)
                    d["cx"] += (pts[i]["x"] - d["cx"]) * f_
                    d["cz"] += (pts[i]["z"] - d["cz"]) * f_
                break
            rem -= seg
            d["cx"], d["cz"] = pts[i]["x"], pts[i]["z"]
        changed += 1
    return changed


def update_abdications(now):
    """禅让后 1 游戏天无人继位 → 该国直接灭亡。"""
    changed = 0
    for c, p in list(players.items()):
        if p.get("abdicated") and not p.get("eliminated"):
            p.setdefault("abdicated_at", now)   # 旧存档兼容：从本次起算
            if now - p["abdicated_at"] >= GAME_DAY_SECS:
                _eliminate_country(c, f"禅让逾一游戏日无人继位（指定人 {p.get('heir')} 未至）。")
                changed += 1
    return changed


def _capture_city(c, tc, target_city, is_cap, extra_bing=0, captured=0):
    """攻城胜利结算：普通城转易主+掠夺三成；都城则灭国。
    extra_bing：攻城存活部队转占领军并入胜者；captured：围城俘虏的守军。"""
    p, tp = players[c], players[tc]
    p["wins"] = p.get("wins", 0) + 1
    if is_cap:
        p["kills"] = p.get("kills", 0) + 1
        seized = list(tp["cities"])
        for city in seized:
            if city not in p["cities"]:
                p["cities"].append(city)
            if city in tp["city_positions"]:
                p["city_positions"][city] = tp["city_positions"][city]
            else:
                alloc_city_pos(c, city)
        # 战利品：铜/银/金板、矿仓全部矿物、兵、粮全部并入胜者
        tore = tp.get("ore", {})
        pore = p.setdefault("ore", {})
        for k, v in tore.items():
            pore[k] = pore.get(k, 0) + v
        p["bing"] += tp["bing"] + int(extra_bing or 0) + int(captured or 0)
        p["liang"] += tp["liang"]
        loot_note = (f"缴获 {tp['bing'] + int(captured or 0):,} 残兵（守军 {tp['bing']:,}+俘虏 {int(captured or 0):,}）"
                     f" + {int(extra_bing or 0):,} 攻城占领军、{tp['liang']:,} 粮、全部钱物")
        tp.update({
            "ore": {}, "liang": 0, "bing": 0,
            "cities": [], "city_positions": {}, "capital": None,
            "eliminated": True, "ready_next": True,
            "explored": {}, "exp_gen": tp.get("exp_gen", 0) + 1,
        })
        # 亡国者未完成的任务（迁都/行军/建城）一并取消
        pending[:] = [t for t in pending if t["country"] != tc]
        _drop_diplomacy(tc)
        tp["allies"] = []
        push_event(f"🔥 {c} 攻破 {tc} 都城【{target_city}】，{tc} 灭国！{loot_note}。", "ALL")
        check_next_day()
        update_era()
    else:
        is_granary = target_city == (tp.get("granary") or tp.get("capital"))
        loot_g = int(money_value(tp) * 0.3)
        loot_l = int(tp["liang"] * (0.6 if is_granary else 0.3))  # 破粮仓城劫走六成粮
        pay_money(tp, loot_g)
        tp["liang"] -= loot_l
        tp["bing"] = max(0, tp["bing"] - int(tp["bing"] * 0.3))
        tp["cities"].remove(target_city)
        old_pos = tp["city_positions"].pop(target_city, None)
        if target_city not in p["cities"]:
            p["cities"].append(target_city)
        p["city_positions"][target_city] = old_pos or {"x": 0, "z": 0}
        if is_granary:
            tp["granary"] = tp["capital"] if tp["capital"] in tp["cities"] else (tp["cities"][0] if tp["cities"] else None)
        earn_money(p, loot_g)
        p["liang"] += loot_l
        push_event(
            f"🏆 {c} 攻下 {tc} 的【{target_city}】！" +
            (f" 破粮仓劫得 {loot_l:,} 粮！" if is_granary else ""), "ALL")
        update_era()


def _explore_circle(expl, x, z, r):
    """把半径 r 的圆形视野点亮进探索网格。"""
    c = EXPLORE_CELL
    g0x, g0z = math.floor(x / c), math.floor(z / c)
    gr = int(r / c) + 1
    for gx in range(g0x - gr, g0x + gr + 1):
        for gz in range(g0z - gr, g0z + gr + 1):
            if math.hypot((gx + 0.5) * c - x, (gz + 0.5) * c - z) <= r + c * 0.5:
                expl[f"{gx},{gz}"] = 1


def _task_pos(t, now):
    """任务车队当前世界坐标（沿 via 折线插值，与前端 tutConvoyPos 一致）。"""
    d = t["data"]
    pts = [{"x": d.get("fromX", 0), "z": d.get("fromZ", 0)}]
    pts += [{"x": v["x"], "z": v["z"]} for v in d.get("via", [])]
    pts.append({"x": d.get("toX", 0), "z": d.get("toZ", 0)})
    dur = t["finish"] - t["start"]
    prog = max(0.0, min(1.0, (now - t["start"]) / dur)) if dur > 0 else 0.0
    segs = [math.hypot(pts[i]["x"] - pts[i - 1]["x"], pts[i]["z"] - pts[i - 1]["z"])
            for i in range(1, len(pts))]
    tot = sum(segs) or 1.0
    dd = prog * tot
    for i, L in enumerate(segs):
        if dd <= L or i == len(segs) - 1:
            tt = dd / L if L > 0 else 0
            return (pts[i]["x"] + (pts[i + 1]["x"] - pts[i]["x"]) * min(1, tt),
                    pts[i]["z"] + (pts[i + 1]["z"] - pts[i]["z"]) * min(1, tt))
        dd -= L
    return pts[0]["x"], pts[0]["z"]


def update_sieges(now):
    """围城结算：攻方强度衰减、守方实时城防对抗；到期判胜负。返回变化数。"""
    changed = 0
    for s in list(sieges):
        c, tc = s["attacker"], s["target_c"]
        p, tp = players.get(c), players.get(tc)
        if not p or not tp or p.get("eliminated") or tp.get("eliminated"):
            sieges.remove(s)
            changed += 1
            continue
        city = s["city"]
        # 守方已迁都 → 围攻扑空，转为对该城的普通攻城
        if city != tp["capital"]:
            sieges.remove(s)
            def_s2 = calc_def_score(tp, False, city_levels.get(city, 1))
            if city in tp["cities"]:
                if s["atk"] > def_s2:
                    _capture_city(c, tc, city, False)
                else:
                    tp["bing"] = max(0, tp["bing"] - int(tp["bing"] * 0.1))
                    push_event(f"🛡️ {tc} 已迁都，围攻军扑空，【{city}】守住了！", "ALL")
            changed += 1
            continue
        dt = max(0.0, min(5.0, now - s.get("last", now)))
        s["last"] = now
        def_s = calc_def_score(tp, True, city_levels.get(city, 1))
        # 攻方强度：守防压制 + 自损衰减
        s["atk"] -= def_s * SIEGE_DEF_PRESS * dt + s["atk"] * SIEGE_ATK_BLEED * dt
        # 守方流血：围攻磨掉守军——其中 40% 被俘投降（破城时成为缴获残兵）
        lost_b = int(s["atk"] * 0.0004 * dt)
        tp["bing"] = max(0, tp["bing"] - lost_b)
        s["captured"] = s.get("captured", 0) + int(lost_b * 0.4)
        if s["atk"] <= 0 or def_s <= 0:
            sieges.remove(s)
            if def_s <= 0:
                _capture_city(c, tc, city, True,
                              extra_bing=s["send_bing"], captured=s.get("captured", 0))
            else:
                push_event(f"🛡️ {tc} 都城【{city}】瓦解了 {c} 的围攻！", "ALL")
            changed += 1
            continue
        if now >= s["end"]:
            sieges.remove(s)
            if s["atk"] > def_s:
                _capture_city(c, tc, city, True,
                              extra_bing=s["send_bing"], captured=s.get("captured", 0))
            else:
                tp["bing"] = max(0, tp["bing"] - int(tp["bing"] * 0.05))
                push_event(f"🛡️ {tc} 都城【{city}】击退围攻，{c} 攻城部队溃散撤回！", "ALL")
            changed += 1
    return changed


def update_mines(now):
    """矿队状态机：travel→work（定时产矿）→return（带回矿石与矿工）。返回变化数。"""
    changed = 0
    for m in list(mines):
        p = players.get(m["country"])
        if not p or p.get("eliminated"):
            mines.remove(m)
            changed += 1
            continue
        # 矿工途中搭桥：到点落图
        for b in list(m.get("planned_bridges") or []):
            if b.get("reveal_at", 1e18) <= now:
                b.pop("reveal_at", None)
                b.pop("frac", None)
                if len(bridges) < MAX_BRIDGES:
                    bridges.append(b)
                m["planned_bridges"].remove(b)
                changed += 1
        if m["phase"] == "travel":
            if now >= m["start"] + m["dur"]:
                m["phase"] = "work"
                m["work_end"] = now + MINE_WORK_SECS
                m["next_roll"] = now + MINE_ROLL_SECS
                push_event(f"⛏ {p['guohao']}·{m['country']} 的矿工抵达矿点，开始采矿。", "ALL")
                changed += 1
        elif m["phase"] == "work":
            mult = m.get("mult", 1)
            # 服务重启等情况下最多补算整个采矿期，防死循环
            m["next_roll"] = max(m.get("next_roll", 0), m["work_end"] - MINE_WORK_SECS)
            while m["next_roll"] <= now < m["work_end"]:
                m["next_roll"] += MINE_ROLL_SECS
                for _ in range(m["miners"] * mult):
                    if sum(m["loot"].values()) >= MINE_LOOT_CAP:
                        break
                    r = random.random()
                    acc = 0.0
                    for ot, pr in ORE_ROLL:
                        acc += pr
                        if r < acc:
                            m["loot"][ot] = m["loot"].get(ot, 0) + 1
                            break
                changed += 1
            # 采满上限或到期 → 提前返程
            if now >= m["work_end"] or sum(m["loot"].values()) >= MINE_LOOT_CAP:
                m["phase"] = "return"
                m["start"] = now
                if now < m["work_end"]:
                    push_event(f"⛏ {m['country']} 的矿队采满 {MINE_LOOT_CAP} 单位矿，提前返程。", "ALL")
                changed += 1
        elif m["phase"] == "return":
            if now >= m["start"] + m["dur"]:
                mines.remove(m)
                ore = p.setdefault("ore", {})
                tot = 0
                for k, v in m["loot"].items():
                    ore[k] = ore.get(k, 0) + v
                    tot += v
                p["bing"] += m["miners"]
                push_event(
                    f"⛏ {p['guohao']}·{m['country']} 矿工归来，带回 {tot} 单位矿石"
                    f"（{_ore_brief(m['loot'])}）。", "ALL")
                changed += 1
    return changed


def _ore_brief(loot):
    parts = [f"{ORE_NAMES[k]}{v}" for k, v in loot.items() if v]
    return "、".join(parts) if parts else "无"


def update_exploration(now):
    """城池/行军车队/桥梁持续点亮周围迷雾，返回新增格子数。"""
    added = 0
    for c, p in players.items():
        if p.get("eliminated"):
            continue
        expl = p.setdefault("explored", {})
        before = len(expl)
        for pos in p["city_positions"].values():
            _explore_circle(expl, pos["x"], pos["z"], VISION_CITY)
        for t in pending:
            if t["country"] == c and t["kind"] in ("march", "move_capital"):
                cx, cz = _task_pos(t, now)
                _explore_circle(expl, cx, cz, VISION_CONVOY)
        for b in bridges:
            if b.get("country") == c:
                _explore_circle(expl, b["x"], b["z"], VISION_BRIDGE)
        for m in mines:
            if m["country"] == c:
                _explore_circle(expl, m["x"], m["z"], VISION_CONVOY)
        added += len(expl) - before
    return added


def process_pending():
    """结算到期任务 + 揭示军队抵达过河点后搭成的桥，返回变化数量。"""
    now = _now()
    revealed = 0
    for t in pending:
        pl = t["data"].get("planned_bridges") or []
        if not pl:
            continue
        keep = []
        for b in pl:
            if b.get("reveal_at", 1e18) <= now:
                b.pop("reveal_at", None)
                b.pop("frac", None)
                if len(bridges) < MAX_BRIDGES:
                    bridges.append(b)
                    revealed += 1
            else:
                keep.append(b)
        t["data"]["planned_bridges"] = keep
    done = [t for t in pending if t["finish"] <= now]
    for t in done:
        pending.remove(t)
        try:
            _resolve_task(t)
        except Exception:
            pass
    return len(done) + revealed


_ticker_started = False


def _start_ticker():
    """后台线程：定期结算到期任务并广播，让客户端实时看到兵到/城成。"""
    global _ticker_started
    if _ticker_started:
        return
    _ticker_started = True

    def loop():
        import time
        while True:
            time.sleep(0.5)
            with lock:
                n = (process_pending() + update_exploration(_now()) + update_mines(_now())
                     + update_sieges(_now()) + check_next_day(_now())
                     + update_encounters(_now()) + update_chases(_now()) + update_abdications(_now())
                     + update_city_blocks(_now()))
                update_era()
            if n:
                save_state()
                try:
                    from asgiref.sync import async_to_sync
                    from channels.layers import get_channel_layer
                    layer = get_channel_layer()
                    if layer:
                        async_to_sync(layer.group_send)('sandbox_all', {'type': 'sandbox_update'})
                except Exception:
                    pass

    threading.Thread(target=loop, daemon=True).start()


def calc_def_score(tp, is_capital, level=1):
    if tp["bing"] <= 0 or tp["liang"] <= 0:
        return 0.0
    supply_liang = min(tp["liang"], tp["bing"] * 5)
    city_factor = (0.75 if is_capital else 0.5) * LEVEL_MULT.get(level, 1.0)
    return tp["bing"] * (supply_liang / 2.0) * city_factor


def _city_income(city, pos, lv):
    """每城每日产粮：平原丰产、水边次之、山地贫瘠；城级加成。"""
    e = _elev_at(pos["x"], pos["z"], set())
    if e >= MOUNTAIN_ELEV:
        f = 0.4
    elif e < WATER_ELEV:
        f = 0.5
    elif e < 8:
        f = 0.7
    else:
        f = 1.0
    return int(CITY_INCOME_BASE * LEVEL_MULT.get(lv, 1.0) * f)


def check_next_day(now=None):
    """时钟驱动的日更：跨过游戏午夜 → 行动点回满 + 各城产粮。返回变化数。"""
    global day, day0
    now = _now() if now is None else now
    if not day0 or day0 > now:
        # 旧存档无 day0（或被写坏）：按当前天数回推纪元起点
        day0 = now - (day - 1) * GAME_DAY_SECS
        return 0
    nd = int((now - day0) / GAME_DAY_SECS) + 1
    if nd <= day:
        return 0
    day = nd
    active_players = [p for p in players.values() if not p.get("eliminated")]
    for p in active_players:
        p["ap"] = 20
        income = sum(
            _city_income(ct, pos, city_levels.get(ct, 1))
            for ct, pos in p.get("city_positions", {}).items()
            if ct in p.get("cities", [])
        )
        p["liang"] += income
        if income > 0:
            push_event(f"🌅 第 {day} 天：行动点回满；各城产粮 +{income:,}。", _player_country(p))
    push_event(f"🌅 进入第 {day} 天，行动点恢复至 20。", "ALL")
    # 天降随机事件：每日清晨 35% 概率
    if active_players and random.random() < 0.35:
        kind = random.choices(
            ["harvest", "locust", "refugee", "vein", "merchant", "bandit"],
            weights=[22, 18, 20, 20, 12, 8])[0]
        tgt = random.choice(active_players)
        tc = _player_country(tgt)
        if kind == "harvest":
            for pp in active_players:
                pp["liang"] += 400
            push_event("🌾 丰年！天下皆得粮 +400。", "ALL")
        elif kind == "locust":
            for pp in active_players:
                pp["liang"] = max(0, pp["liang"] - 300)
            push_event("🦗 蝗灾过境！各国粮 -300。", "ALL")
        elif kind == "refugee":
            tgt["bing"] += 200
            push_event(f"🚶 流民来投，{tgt['guohao']}·{tc} 兵 +200。", "ALL")
        elif kind == "vein":
            tgt.setdefault("ore", {})["copper"] = tgt.get("ore", {}).get("copper", 0) + 30
            push_event(f"⛰ 山中发现矿脉！{tgt['guohao']}·{tc} 得铜板 +30。", "ALL")
        elif kind == "merchant":
            tgt.setdefault("ore", {})["silver"] = tgt.get("ore", {}).get("silver", 0) + 2
            push_event(f"🐫 丝路商队过境，{tgt['guohao']}·{tc} 得银板 +2。", "ALL")
        else:
            loss = int(tgt["bing"] * 0.05)
            tgt["bing"] -= loss
            push_event(f"🏴‍☠️ 山匪袭扰！{tgt['guohao']}·{tc} 损兵 {loss:,}。", "ALL")
    return 1


def _clock_payload(now=None):
    """游戏时钟：frac=当天进度(0~1)，hhmm=24小时制当前时刻。"""
    now = _now() if now is None else now
    frac = ((now - day0) % GAME_DAY_SECS) / GAME_DAY_SECS
    hh = int(frac * 24)
    mm = int(frac * 1440) % 60
    return {"frac": frac, "hhmm": f"{hh:02d}:{mm:02d}", "secs": GAME_DAY_SECS}


def _player_country(p):
    for c, q in players.items():
        if q is p:
            return c
    return "ALL"


# ===== 朝代纪元 =====
HAN_NUM = {1: "一", 2: "两", 3: "三", 4: "四", 5: "五",
           6: "六", 7: "七", 8: "八", 9: "九", 10: "十"}


def han_num(n):
    if n <= 10:
        return HAN_NUM.get(n, str(n))
    if n < 20:
        return "十" + HAN_NUM.get(n - 10, "")
    tens, ones = divmod(n, 10)
    return HAN_NUM.get(tens, str(tens)) + "十" + (HAN_NUM.get(ones, "") if ones else "")


def _alive_countries():
    return [c for c, p in players.items() if not p.get("eliminated")]


def era_label():
    if era["kind"] == "dynasty":
        return f"{era.get('dynasty_guohao', '?')}朝"
    if era.get("n", 0) >= 2:
        return f"{han_num(era['n'])}国时期"
    return "未定时期"


def update_era():
    """重算纪元：朝代存活→保持；朝代亡→剩1国开新朝、剩多国回多国时期；
    多国时期数量变化也记录。任何状态更换写史书 + 广播事件。"""
    alive = _alive_countries()
    dyn = era.get("dynasty")
    dyn_alive = dyn in players and not players[dyn].get("eliminated")
    if dyn_alive:
        desired = {"kind": "dynasty", "dynasty": dyn,
                   "dynasty_guohao": players[dyn]["guohao"], "n": 1}
    elif len(alive) == 1:
        w = alive[0]
        desired = {"kind": "dynasty", "dynasty": w,
                   "dynasty_guohao": players[w]["guohao"], "n": 1}
    else:
        desired = {"kind": "multi", "dynasty": None,
                   "dynasty_guohao": None, "n": len(alive)}
    if (desired["kind"], desired.get("dynasty"), desired["n"]) == \
       (era["kind"], era.get("dynasty"), era.get("n", 0)):
        return
    era.update(desired)
    if era["kind"] == "dynasty":
        w = era["dynasty"]
        wp = players[w]
        entry = {
            "day": day, "kind": "dynasty", "dynasty": wp["guohao"],
            "emperor": f"{wp['title']}·{wp['name']}", "country": w,
            "text": f"👑 【{wp['guohao']}朝】开朝！开国皇帝 {wp['title']}·{wp['name']}（{wp['guohao']}·{w}）",
        }
        era_history.append(entry)
        push_event(f"👑 {wp['guohao']}·{w} 统一天下，建立【{wp['guohao']}朝】！后来者皆为反叛王。", "ALL")
    else:
        n = era["n"]
        cs = [{"country": c, "guohao": players[c]["guohao"],
               "name": players[c]["name"], "title": players[c]["title"]}
              for c in alive]
        listing = "、".join(f"{x['guohao']}·{x['country']}（{x['title']}·{x['name']}）" for x in cs)
        entry = {
            "day": day, "kind": "multi", "n": n, "countries": cs,
            "text": f"⚔️ 【{han_num(n)}国时期】{('　诸侯：' + listing) if cs else ''}",
        }
        era_history.append(entry)
        push_event(f"⚔️ 天下进入【{han_num(n)}国时期】！", "ALL")
    del era_history[:-200]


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


def register(name, guohao, country, title, old_tok=None):
    """Returns (ok, token)."""
    # 传位继位：有已禅让的国家指定该君主名为继承人 → 直接继承该国（国号/国名保持传位者的，不可改）
    for c2, p2 in players.items():
        if p2.get("abdicated") and p2.get("heir") == name and not p2.get("eliminated"):
            p2["name"] = name
            p2["title"] = title or p2["title"]   # 代号（称号）随新君主，可改
            p2["abdicated"] = False
            p2["abdicated_at"] = None
            p2["heir"] = None
            # 新君继位：清掉旧主/其他残余 token，防止旧 token 控制已易主的国
            for t in [t for t, cn in tokens.items() if cn == c2]:
                online_channels.pop(t, None)
                del tokens[t]
            tok = secrets.token_hex(16)
            tokens[tok] = c2
            entry = {"day": day, "kind": "succeed", "country": c2,
                     "text": f"👑 {name} 受禅继位，承【{p2['guohao']}·{c2}】大统。"}
            era_history.append(entry)
            del era_history[:-200]
            push_event(f"👑 {name} 受禅继位，承【{p2['guohao']}·{c2}】大统！", "ALL")
            return True, tok
    if not all([name, guohao, country, title]):
        return False, ""
    if any(len(s) > MAX_FIELD_LEN for s in (name, guohao, country, title)):
        return False, ""
    if country in players and not players[country].get("eliminated"):
        return False, ""
    if len([p for p in players.values() if not p.get("eliminated")]) >= MAX_PLAYERS:
        return False, ""
    # 重开：作废旧 token（自己重开 / 亡国国名被他人重建，防止旧 token 控制新国）
    if old_tok:
        tokens.pop(old_tok, None)
    if country in players:
        for k in [t for t, cn in tokens.items() if cn == country]:
            del tokens[k]
    color = PALETTE[len(players) % len(PALETTE)]
    players[country] = {
        "name": name, "guohao": guohao, "country": country, "title": title,
        "color": color, "capital": None, "cities": [], "city_positions": {},
        "bing": 6000, "sword": 7000, "horse": 6758,
        "liang": 100000, "ap": 20, "ready_next": False, "eliminated": False,
        "explored": {}, "exp_gen": 0, "wins": 0, "kills": 0, "ore": {"copper": 100},
        "weapon": 1, "created": _now(), "granary": None,
        "allies": [],
    }
    tok = secrets.token_hex(16)
    tokens[tok] = country
    push_event(f"🎺 {name} 建立【{guohao}·{country}】。", "ALL")
    # 朝代时期加入者视为反叛王：记入史书，朝代状态不变
    if era.get("kind") == "dynasty" and era.get("dynasty") in players \
            and not players[era["dynasty"]].get("eliminated"):
        entry = {
            "day": day, "kind": "rebel", "country": country,
            "name": name, "guohao": guohao, "dynasty": era["dynasty_guohao"],
            "text": f"⚔️ {name} 于【{era['dynasty_guohao']}朝】起兵反叛，建【{guohao}·{country}】。",
        }
        era_history.append(entry)
        del era_history[:-200]
        push_event(f"⚔️ {name} 起兵反叛【{era['dynasty_guohao']}朝】！", "ALL")
    update_era()
    return True, tok


def action_abdicate(country, heir):
    """禅让退位：指定继承人名后交出国家控制权，国家转为离线（受离线保护）。
    之后以该名字注册的人将自动继承此国（国号/国名不可改）。"""
    p = players[country]
    if p.get("abdicated"):
        push_event("❌ 已禅让大位，只能旁观。", country)
        return
    if not p.get("capital") or p["capital"] == "未定都":
        push_event("❌ 请先定都——点你的城 →【设为都城】，定都后才能操作。", country)
        return
    heir = (heir or "").strip()
    if p.get("eliminated") or not heir or len(heir) > MAX_FIELD_LEN:
        push_event("❌ 请填写有效的继承人名。", country)
        return
    p["heir"] = heir
    p["abdicated"] = True
    p["abdicated_at"] = _now()   # 1 游戏天无人继位则亡国
    # 视为下线：作废所有 token、移除活跃连接与在线记录
    for t in [t for t, cn in tokens.items() if cn == country]:
        online_channels.pop(t, None)
        del tokens[t]
    last_seen.pop(country, None)
    entry = {"day": day, "kind": "abdicate", "country": country,
             "text": f"🕊 {p['title']}·{p['name']} 禅让【{p['guohao']}·{country}】大位，待【{heir}】继位。"}
    era_history.append(entry)
    del era_history[:-200]
    push_event(f"🕊 {p['guohao']}·{country} 君主禅让，待 {heir} 继位。", "ALL")


def action_build_city(country, city_name, x=None, z=None):
    p = players[country]
    if p.get("eliminated") or p["ap"] < 1:
        push_event("❌ 当前无法建城（请检查行动点或今日状态）。", country)
        return
    if any(t["kind"] == "build_city" and t["country"] == country for t in pending):
        push_event("❌ 已有城池在建造中。", country)
        return
    clean_name = (city_name or "").strip()[:24] or suggest_city_name(country)
    all_existing = set()
    for info in players.values():
        all_existing.update(info.get("cities", []))
    for t in pending:
        if t["kind"] == "build_city":
            all_existing.add(t["data"]["city"])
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

    # 建城时长按距都城（或首城）距离算
    base_pos = None
    src_city = p["capital"] or (p["cities"][0] if p["cities"] else None)
    if src_city and src_city in p["city_positions"]:
        base_pos = p["city_positions"][src_city]
    dist = math.hypot(fx - (base_pos["x"] if base_pos else 0), fz - (base_pos["z"] if base_pos else 0))
    secs = max(BUILD_MIN, min(BUILD_MAX, BUILD_BASE + dist * BUILD_PER_UNIT))

    p["ap"] -= 1
    schedule("build_city", country, secs, {"city": clean_name, "x": round(fx, 2), "z": round(fz, 2)})
    push_event(f"🔨 开始建造【{clean_name}】，距都城 {dist:.0f} 里，约 {secs:.0f} 秒后完工。", "ALL")


def action_set_capital(country, target_cap):
    p = players[country]
    target_cap = (target_cap or "").strip()
    if p.get("eliminated") or p["ap"] < 1:
        push_event("❌ 当前无法定都/迁都。", country)
        return
    if target_cap not in p["cities"] or p["capital"] == target_cap:
        push_event("❌ 城池无效或已是都城。", country)
        return
    if any(t["kind"] == "move_capital" and t["country"] == country for t in pending):
        push_event("❌ 迁都正在进行中。", country)
        return
    # 迁都时长按旧都→新都路线算：过河走桥或搭桥，翻山加时
    old_pos = p["city_positions"].get(p["capital"]) if p["capital"] else None
    new_pos = p["city_positions"].get(target_cap, {"x": 0, "z": 0})
    fx = old_pos["x"] if old_pos else new_pos["x"]
    fz = old_pos["z"] if old_pos else new_pos["z"]
    route = analyze_route(fx, fz, new_pos["x"], new_pos["z"], use_bridges=True, builder=country)
    secs = route["dist"] * MOVE_PER_UNIT + route["bridge_secs"] + route["mountain_len"] * MOUNTAIN_PER_UNIT
    secs = max(MOVE_MIN, min(MOVE_MAX, secs))
    p["ap"] -= 1
    now = _now()
    for pb_ in route["planned"]:
        pb_["reveal_at"] = now + secs * pb_.get("frac", 1.0)
    schedule("move_capital", country, secs, {
        "target": target_cap,
        "fromX": fx, "fromZ": fz,
        "toX": new_pos["x"], "toZ": new_pos["z"],
        "via": route["path"][1:-1],
        "planned_bridges": route["planned"],
    })
    extra = _route_note(route)
    push_event(
        f"👑 {p['guohao']}·{country} 开始迁都【{target_cap}】，"
        f"行程 {route['dist']:.0f} 里{extra}，约 {secs:.0f} 秒后完成。", "ALL")


def action_upgrade_city(country, target_city):
    """升级城池：县城→郡城→王城，耗银+行动点，延时完工。被占领的城保留等级。"""
    p = players[country]
    if p.get("abdicated"):
        push_event("❌ 已禅让大位，只能旁观。", country)
        return
    if not p.get("capital") or p["capital"] == "未定都":
        push_event("❌ 请先定都——点你的城 →【设为都城】，定都后才能操作。", country)
        return
    target_city = (target_city or "").strip()
    if p.get("eliminated") or p["ap"] < 1:
        push_event("❌ 当前无法升级城池。", country)
        return
    if target_city not in p["cities"]:
        push_event("❌ 城池无效。", country)
        return
    lv = city_levels.get(target_city, 1)
    if lv >= 3:
        push_event(f"❌ 【{target_city}】已是王城，无法继续升级。", country)
        return
    if any(t["kind"] == "upgrade_city" and t["country"] == country
           and t["data"].get("city") == target_city for t in pending):
        push_event(f"❌ 【{target_city}】正在升级中。", country)
        return
    gold_cost, ap_cost, secs = UPGRADE_COST[lv + 1]
    if money_value(p) < gold_cost or p["ap"] < ap_cost:
        push_event(f"❌ 升级需 {gold_cost} 铜板 + {ap_cost} 行动点。", country)
        return
    pay_money(p, gold_cost)
    p["ap"] -= ap_cost
    schedule("upgrade_city", country, secs, {"city": target_city, "level": lv + 1})
    push_event(
        f"🏗️ {p['guohao']}·{country} 开始升级【{target_city}】"
        f"为{LEVEL_NAMES[lv + 1]}，约 {secs} 秒后完工。", "ALL")


def _route_note(route):
    """行军/迁都战报附加说明：走桥、搭桥、翻山。"""
    notes = []
    if route["used"]:
        notes.append(f"过已建成桥 {len(route['used'])} 座")
    if route["built"]:
        notes.append(f"逢水搭桥 {len(route['built'])} 座")
    if route["mountain_len"] >= 0.5:
        notes.append(f"翻山 {route['mountain_len']:.0f} 里")
    return "（" + "，".join(notes) + "）" if notes else ""


def action_scout(country, target_c):
    p = players[country]
    if p.get("abdicated"):
        push_event("❌ 已禅让大位，只能旁观。", country)
        return
    if not p.get("capital") or p["capital"] == "未定都":
        push_event("❌ 请先定都——点你的城 →【设为都城】，定都后才能操作。", country)
        return
    target_c = (target_c or "").strip()
    if p.get("eliminated") or p["ap"] < 1 or money_value(p) < 1:
        push_event("❌ 行动点或钱不足（需 1 行动点 + 1 铜板）。", country)
        return
    if target_c not in players or players[target_c].get("eliminated"):
        push_event("❌ 目标国家无效。", country)
        return
    pay_money(p, 1)
    p["ap"] -= 1
    tp = players[target_c]
    if random.random() < 0.10:
        push_event(f"🕵️ 探查【{target_c}】失败，耗费 1 两。", country)
    else:
        push_event(
            f"🕵️ 【{tp['guohao']}·{target_c}】都城：{tp['capital'] or '无'}｜城数：{len(tp['cities'])}｜兵：{tp['bing']:,}｜钱：{money_value(tp):,} 铜板｜粮：{tp['liang']:,}",
            country,
        )


def action_buy_liang(country, amount):
    p = players[country]
    if p.get("abdicated"):
        push_event("❌ 已禅让大位，只能旁观。", country)
        return
    if not p.get("capital") or p["capital"] == "未定都":
        push_event("❌ 请先定都——点你的城 →【设为都城】，定都后才能操作。", country)
        return
    if p.get("eliminated") or p["ap"] < 1:
        push_event("❌ 当前无法屯粮。", country)
        return
    if amount <= 0 or amount % 100 != 0 or amount > 1000000:
        push_event("❌ 购粮需为 100 的倍数（3 两/100 斤）。", country)
        return
    cost = (amount // 100) * 3
    if money_value(p) < cost:
        push_event(f"❌ 钱不足，需 {cost} 铜板。", country)
        return
    pay_money(p, cost)
    p["liang"] += amount
    p["ap"] -= 1
    push_event(f"🌾 购得 {amount:,} 斤粮草（耗 {cost} 铜板，余粮 {p['liang']:,}）。", country)


def action_buy_bing(country, amount):
    p = players[country]
    if p.get("abdicated"):
        push_event("❌ 已禅让大位，只能旁观。", country)
        return
    if not p.get("capital") or p["capital"] == "未定都":
        push_event("❌ 请先定都——点你的城 →【设为都城】，定都后才能操作。", country)
        return
    if p.get("eliminated") or p["ap"] < 1:
        push_event("❌ 当前无法屯兵。", country)
        return
    if amount <= 0 or amount % 1000 != 0 or amount > 1000000:
        push_event("❌ 屯兵需为 1000 的倍数（3 两/1000 兵）。", country)
        return
    wname, wmult, wprice = wpn(p)
    cost = (amount // 1000) * 3 + int(amount * wprice)
    if money_value(p) < cost:
        push_event(f"❌ 钱不足，需 {cost} 铜板（募军+装备{wname}）。", country)
        return
    pay_money(p, cost)
    p["bing"] += amount
    p["ap"] -= 1
    push_event(f"⚔️ 募得 {amount:,} 兵力（耗 {cost} 铜板含{wname}装备，现有兵 {p['bing']:,}）。", country)


def action_upgrade_weapon(country):
    """升级武器：全军换下一级装备，耗 兵力×0.01 铜板。"""
    p = players[country]
    if p.get("abdicated"):
        push_event("❌ 已禅让大位，只能旁观。", country)
        return
    if not p.get("capital") or p["capital"] == "未定都":
        push_event("❌ 请先定都——点你的城 →【设为都城】，定都后才能操作。", country)
        return
    lv = p.get("weapon", 1)
    if p.get("eliminated") or lv >= WEAPON_MAX:
        push_event("❌ 已是最高级武器【宝刀】。", country)
        return
    cost = int(p["bing"] * 0.01)
    if cost <= 0:
        push_event("❌ 兵力为零，无军可装。", country)
        return
    if money_value(p) < cost:
        push_event(f"❌ 钱不足，全军换装需 {cost} 铜板。", country)
        return
    pay_money(p, cost)
    p["weapon"] = lv + 1
    push_event(
        f"⚔️ {p['guohao']}·{country} 全军换装【{WEAPONS[lv + 1][0]}】！"
        f"攻击力 ×{WEAPONS[lv + 1][1]}（耗 {cost} 铜板）。", "ALL")


def action_build_bridge(country, x, z):
    """提前在河流/湖泊上选点造桥。"""
    p = players[country]
    if p.get("abdicated"):
        push_event("❌ 已禅让大位，只能旁观。", country)
        return
    if not p.get("capital") or p["capital"] == "未定都":
        push_event("❌ 请先定都——点你的城 →【设为都城】，定都后才能操作。", country)
        return
    if p.get("eliminated") or p["ap"] < 1:
        push_event("❌ 当前无法造桥。", country)
        return
    if money_value(p) < BRIDGE_GOLD:
        push_event(f"❌ 钱不足，造桥需 {BRIDGE_GOLD} 铜板。", country)
        return
    try:
        bx, bz = float(x), float(z)
    except (ValueError, TypeError):
        push_event("❌ 造桥位置无效。", country)
        return
    if math.hypot(bx, bz) > 80:
        push_event("❌ 造桥位置超出疆域范围。", country)
        return
    # 需在河流/湖泊上或紧邻水边
    flat = _flat_points()
    near_water = _elev_at(bx, bz, flat) < 8
    if not near_water:
        for ang in range(0, 360, 45):
            r = math.radians(ang)
            if _elev_at(bx + math.cos(r) * 3, bz + math.sin(r) * 3, flat) < WATER_ELEV:
                near_water = True
                break
    if not near_water:
        push_event("❌ 需在河流或湖泊上选址造桥。", country)
        return
    # 实测两轴水宽，桥向取较窄的跨越方向，跨度按真实水宽
    wx = _water_extent(bx, bz, 1, 0, flat)
    wz = _water_extent(bx, bz, 0, 1, flat)
    if wx and wz:
        axis, width = ("x", wx) if wx <= wz else ("z", wz)
    elif wx or wz:
        axis, width = ("x", wx) if wx else ("z", wz)
    else:
        axis, width = "x", 2.0
    p["ap"] -= 1
    pay_money(p, BRIDGE_GOLD)
    nb = {
        "id": secrets.token_hex(5),
        "x": round(bx, 2), "z": round(bz, 2),
        "dir": [1, 0] if axis == "x" else [0, 1],
        "span": round(max(0.5, min(5.0, width / 2 + 0.3)), 2),
        "country": country, "name": f"{p['guohao']}·桥",
    }
    bridges.append(nb)
    push_event(f"🌉 {p['guohao']}·{country} 建成一座桥（{bx:.0f}, {bz:.0f}），耗 {BRIDGE_GOLD} 两。", "ALL")


def action_attack(country, target_c, target_city, send_bing, send_liang, use_bridges=True, joint=False,
                  route=None, avoid=False):
    p = players[country]
    if p.get("abdicated"):
        push_event("❌ 已禅让大位，只能旁观。", country)
        return
    if not p.get("capital") or p["capital"] == "未定都":
        push_event("❌ 请先定都——点你的城 →【设为都城】，定都后才能操作。", country)
        return
    target_c = (target_c or "").strip()
    target_city = (target_city or "").strip()
    if p.get("eliminated") or p["ap"] < 1:
        push_event("❌ 当前无法出兵。", country)
        return
    if target_c == country or target_c not in players or players[target_c].get("eliminated"):
        push_event("❌ 目标国家无效。", country)
        return
    tp = players[target_c]
    pact = protected_from(country, target_c)
    besieged_help = pact and any(s["target_c"] == target_c and s["city"] == target_city for s in sieges)
    if pact and not besieged_help:
        push_event(f"❌ 与 {target_c} 处于{pact}关系，不能对其出兵。", country)
        return
    if besieged_help:
        push_event(f"🤝 该城正被围攻——{pact}关系下你的部队将作为援军驰援 {target_c}！", country)
    if not is_online(target_c):
        push_event(f"❌ {target_c} 不在线，无法偷袭。", country)
        return
    nb = newbie_left(target_c)
    if nb > 0:
        push_event(f"❌ {target_c} 新手保护中（还剩 {nb} 秒），不可偷袭。", country)
        return
    if target_city not in tp["cities"]:
        push_event("❌ 目标城池不存在。", country)
        return
    # 联军模式：兵粮上限=同盟总和，按比例从各盟国（含自己）扣除
    members = [country]
    if joint:
        members = [c2 for c2 in [country] + p.get("allies", [])
                   if c2 in players and not players[c2].get("eliminated")]
        if len(members) < 2:
            push_event("❌ 没有可出兵的盟友。", country)
            return
        tot_b = sum(players[m]["bing"] for m in members)
        tot_l = sum(players[m]["liang"] for m in members)
        if send_bing <= 0 or send_liang <= 0 or tot_b < send_bing or tot_l < send_liang:
            push_event(f"❌ 联军兵粮不足（联军兵 {tot_b:,} / 粮 {tot_l:,}）。", country)
            return
    elif send_bing <= 0 or send_liang <= 0 or p["bing"] < send_bing or p["liang"] < send_liang:
        push_event("❌ 兵力或粮草不足。", country)
        return

    src_city = p["capital"] or (p["cities"][0] if p["cities"] else None)
    src_pos = alloc_city_pos(country, src_city) if src_city else {"x": 0.0, "z": 0.0}
    dst_pos = dict(alloc_city_pos(target_c, target_city))

    # 路线行军：途经点/城按顺序逐个击破。route = [{x,z,c,city}...]，末站为最终目标
    stops = []
    if isinstance(route, list):
        for r in route[:12]:
            try:
                s_ = {"x": float(r["x"]), "z": float(r["z"])}
            except (TypeError, ValueError, KeyError):
                continue
            rc, rct = (r.get("c") or "").strip(), (r.get("city") or "").strip()
            if rc and rct and rc in players and rct in players[rc]["cities"] and rc != country:
                s_["c"], s_["city"] = rc, rct
            stops.append(s_)
    if not stops or stops[-1].get("city") != target_city or stops[-1].get("c") != target_c:
        stops.append({"x": dst_pos["x"], "z": dst_pos["z"], "c": target_c, "city": target_city})

    p["ap"] -= 1
    if joint:
        # 按各家池子比例扣除兵粮（最后一个国家吃整除余量）
        tb = tot_b or 1
        tl = tot_l or 1
        used_b = used_l = 0
        for i, m in enumerate(members):
            if i == len(members) - 1:
                db, dl = send_bing - used_b, send_liang - used_l
            else:
                db = min(players[m]["bing"], int(send_bing * players[m]["bing"] / tb))
                dl = min(players[m]["liang"], int(send_liang * players[m]["liang"] / tl))
            players[m]["bing"] -= db
            players[m]["liang"] -= dl
            used_b += db
            used_l += dl
    else:
        p["liang"] -= send_liang
    p["created"] = 0        # 主动出击即失去新手保护
    _schedule_march_leg(p, country, send_bing, send_liang,
                        src_pos["x"], src_pos["z"], stops[0], stops[1:],
                        avoid, members if joint else None, use_bridges)


def action_chase(country, task_id, send_bing, send_liang):
    """派军追捕迁都队：朝车队当前位置行军（走桥不飞水），追上按打首都逻辑结算。"""
    p = players[country]
    if p.get("abdicated"):
        push_event("❌ 已禅让大位，只能旁观。", country)
        return
    if not p.get("capital") or p["capital"] == "未定都":
        push_event("❌ 请先定都——点你的城 →【设为都城】，定都后才能操作。", country)
        return
    if p.get("eliminated") or p["ap"] < 1:
        push_event("❌ 当前无法追捕。", country)
        return
    tgt = next((t for t in pending if t["id"] == task_id and t["kind"] == "move_capital"), None)
    if not tgt:
        push_event("❌ 该迁都队已抵达或不存在。", country)
        return
    tc = tgt["country"]
    if tc == country:
        push_event("❌ 不能追捕自己的迁都队。", country)
        return
    pact = protected_from(country, tc)
    if pact:
        push_event(f"❌ 与 {tc} 处于{pact}关系，不能追捕。", country)
        return
    tp = players.get(tc)
    if not tp or tp.get("eliminated"):
        return
    if not is_online(tc):
        push_event(f"❌ {tc} 不在线。", country)
        return
    if newbie_left(tc) > 0:
        push_event(f"❌ {tc} 新手保护中。", country)
        return
    send_bing, send_liang = int(send_bing or 0), int(send_liang or 0)
    if send_bing <= 0 or send_liang <= 0 or p["bing"] < send_bing or p["liang"] < send_liang:
        push_event("❌ 追捕兵力或粮草不足。", country)
        return
    src_pos = p["city_positions"].get(p["capital"], {"x": 0.0, "z": 0.0})
    tx, tz = _task_pos(tgt, _now())
    p["bing"] -= send_bing
    p["liang"] -= send_liang
    p["ap"] -= 1
    p["created"] = 0
    now = _now()
    schedule("chase", country, max(60.0, tgt["finish"] - now + 120.0), {
        "target_task": task_id, "send_bing": send_bing, "send_liang": send_liang,
        "fromX": src_pos["x"], "fromZ": src_pos["z"],
        "cx": src_pos["x"], "cz": src_pos["z"], "last": now,
    })
    push_event(
        f"🏇 {p['guohao']}·{country} 派军追捕 {tc} 的迁都队！"
        f"兵 {send_bing:,} 粮 {send_liang:,}，追上即斩首。", "ALL")


def action_set_granary(country, city):
    """迁移粮食储备城：即时生效，耗 1 行动点（可在敌军行军途中迁）。"""
    p = players[country]
    if p.get("abdicated"):
        push_event("❌ 已禅让大位，只能旁观。", country)
        return
    if p.get("eliminated") or p["ap"] < 1:
        push_event("❌ 当前无法迁粮仓。", country)
        return
    city = (city or "").strip()
    if city not in p["cities"] or city == (p.get("granary") or p.get("capital")):
        push_event("❌ 城池无效或已是粮仓。", country)
        return
    p["ap"] -= 1
    p["granary"] = city
    push_event(f"🌾 {p['guohao']}·{country} 将粮食储备迁至【{city}】。", "ALL")


RAID_GOLD = 10  # 劫粮耗银


def action_breakout(country, send_bing, send_liang):
    """守方突围：耗兵+粮直接削减围攻强度，削光则解围。耗 1 行动点。"""
    p = players[country]
    if p.get("abdicated"):
        push_event("❌ 已禅让大位，只能旁观。", country)
        return
    if not p.get("capital") or p["capital"] == "未定都":
        push_event("❌ 请先定都——点你的城 →【设为都城】，定都后才能操作。", country)
        return
    if p.get("eliminated") or p["ap"] < 1:
        push_event("❌ 当前无法突围。", country)
        return
    s = next((s for s in sieges if s["target_c"] == country), None)
    if not s:
        push_event("❌ 你的都城并未被围。", country)
        return
    send_bing, send_liang = int(send_bing or 0), int(send_liang or 0)
    if send_bing <= 0 or send_liang <= 0 or p["bing"] < send_bing or p["liang"] < send_liang:
        push_event("❌ 突围兵力或粮草不足。", country)
        return
    p["bing"] -= send_bing
    p["liang"] -= send_liang
    p["ap"] -= 1
    s["atk"] -= send_bing * (send_liang / 2.0) * BREAKOUT_POWER * wpn(p)[1]
    push_event(f"⚔️ {country} 组织突围！{send_bing:,} 将士冲击 {s['attacker']} 的包围圈。", "ALL")
    if s["atk"] <= 0:
        sieges.remove(s)
        push_event(f"🛡️ {country} 突围成功！【{s['city']}】解围，{s['attacker']} 溃散！", "ALL")


MINE_MAX_MINERS = 1000


def _flat_nodes():
    return [pos for info in players.values() for pos in info["city_positions"].values()]


def action_send_miners(country, x, z, miners):
    """派矿工去指定地点采矿：行军抵达后驻扎采 90 秒，然后自动回城结矿。"""
    p = players[country]
    if p.get("abdicated"):
        push_event("❌ 已禅让大位，只能旁观。", country)
        return
    if not p.get("capital") or p["capital"] == "未定都":
        push_event("❌ 请先定都——点你的城 →【设为都城】，定都后才能操作。", country)
        return
    if p.get("eliminated") or p["ap"] < 1:
        push_event("❌ 当前无法派矿工。", country)
        return
    miners = int(miners or 0)
    if miners < 10 or miners > MINE_MAX_MINERS or p["bing"] < miners:
        push_event(f"❌ 矿工需 10~{MINE_MAX_MINERS} 且不超过现有兵力。", country)
        return
    if len([m for m in mines if m["country"] == country]) >= MINE_MAX_PER_COUNTRY:
        push_event(f"❌ 最多同时 {MINE_MAX_PER_COUNTRY} 支矿队。", country)
        return
    try:
        fx, fz = float(x), float(z)
    except (TypeError, ValueError):
        return
    e = _elev_at(fx, fz, _flat_nodes())
    if e < WATER_ELEV:
        push_event("❌ 水面不能采矿。", country)
        return
    src_city = p["capital"] or (p["cities"][0] if p["cities"] else None)
    src_pos = p["city_positions"].get(src_city, {"x": 0.0, "z": 0.0}) if src_city else {"x": 0.0, "z": 0.0}
    # 矿工不能飞水面：走桥或现场搭桥，翻山加时
    route = analyze_route(src_pos["x"], src_pos["z"], fx, fz, use_bridges=True, builder=country)
    dur = max(8.0, min(240.0, route["dist"] * MOVE_PER_UNIT + route["bridge_secs"]
                       + route["mountain_len"] * MOUNTAIN_PER_UNIT))
    now = _now()
    for pb_ in route["planned"]:
        pb_["reveal_at"] = now + dur * pb_.get("frac", 1.0)
    mult = MINE_MOUNTAIN_MULT if e >= 100 else 1
    mines.append({
        "id": secrets.token_hex(5), "country": country,
        "fromX": src_pos["x"], "fromZ": src_pos["z"], "x": round(fx, 2), "z": round(fz, 2),
        "via": route["path"][1:-1], "planned_bridges": route["planned"],
        "miners": miners, "loot": {}, "phase": "travel",
        "start": _now(), "dur": dur, "mult": mult,
    })
    p["bing"] -= miners
    p["ap"] -= 1
    push_event(
        f"⛏ {p['guohao']}·{country} 派出 {miners:,} 名矿工前往 ({fx:.0f},{fz:.0f}) 采矿"
        f"{'（山地富矿 ×2）' if mult > 1 else ''}，行程约 {dur:.0f} 秒。", "ALL")


def action_recall_mine(country, mine_id):
    """撤回己方矿队：带上已采的矿即刻返程。"""
    p = players[country]
    if p.get("abdicated"):
        push_event("❌ 已禅让大位，只能旁观。", country)
        return
    if not p.get("capital") or p["capital"] == "未定都":
        push_event("❌ 请先定都——点你的城 →【设为都城】，定都后才能操作。", country)
        return
    m = next((m for m in mines if m["id"] == mine_id), None)
    if not m or m["country"] != country or p.get("eliminated"):
        push_event("❌ 矿队无效。", country)
        return
    if m["phase"] == "return":
        return
    m["phase"] = "return"
    m["start"] = _now()
    push_event(f"⛏ {country} 的矿队提前返程。", "ALL")


def action_raid_mine(country, mine_id):
    """掠夺他国矿队：抢走全部存矿，矿工逃散回家。耗 1 行动点 + 10 两。"""
    p = players[country]
    if p.get("abdicated"):
        push_event("❌ 已禅让大位，只能旁观。", country)
        return
    if not p.get("capital") or p["capital"] == "未定都":
        push_event("❌ 请先定都——点你的城 →【设为都城】，定都后才能操作。", country)
        return
    if p.get("eliminated") or p["ap"] < 1:
        push_event("❌ 当前无法掠夺。", country)
        return
    if money_value(p) < RAID_GOLD:
        push_event(f"❌ 钱不足，掠夺需 {RAID_GOLD} 铜板。", country)
        return
    m = next((m for m in mines if m["id"] == mine_id), None)
    if not m:
        push_event("❌ 该矿队已不在。", country)
        return
    if m["country"] == country:
        push_event("❌ 不能掠夺己方矿队。", country)
        return
    pact = protected_from(country, m["country"])
    if pact:
        push_event(f"❌ 与 {m['country']} 处于{pact}关系，不能掠夺。", country)
        return
    if not is_online(m["country"]):
        push_event(f"❌ {m['country']} 不在线，无法掠夺。", country)
        return
    if newbie_left(m["country"]) > 0:
        push_event(f"❌ {m['country']} 新手保护中，不可掠夺。", country)
        return
    ore = p.setdefault("ore", {})
    tot = 0
    for k, v in m["loot"].items():
        ore[k] = ore.get(k, 0) + v
        tot += v
    tp = players.get(m["country"])
    if tp:
        tp["bing"] += m["miners"]   # 矿工逃回
    mines.remove(m)
    p["ap"] -= 1
    pay_money(p, RAID_GOLD)
    push_event(
        f"🔥 {p['guohao']}·{country} 掠夺了 {m['country']} 的矿队！"
        f"抢走 {tot} 单位矿石（{_ore_brief(m['loot'])}），矿工四散逃回。", "ALL")


def action_sell_ore(country):
    """矿仓全部出售换银两。"""
    p = players[country]
    if p.get("abdicated"):
        push_event("❌ 已禅让大位，只能旁观。", country)
        return
    if not p.get("capital") or p["capital"] == "未定都":
        push_event("❌ 请先定都——点你的城 →【设为都城】，定都后才能操作。", country)
        return
    ore = p.setdefault("ore", {})
    if p.get("eliminated") or not any(ore.values()):
        push_event("❌ 矿仓空空如也。", country)
        return
    total = sum(ORE_PRICE.get(k, 0) * v for k, v in ore.items() if k not in MONEY_PLATES)
    if total <= 0:
        push_event("❌ 没有可卖的矿石——铜/银/金板是钱币不用卖，只有石头和钻石能换钱。", country)
        return
    brief = _ore_brief({k: v for k, v in ore.items() if k not in MONEY_PLATES})
    earn_money(p, round(total, 2))
    for k in list(ore.keys()):
        if k not in MONEY_PLATES:
            del ore[k]
    push_event(f"💰 {p['guohao']}·{country} 售出矿石（{brief}），得 {total:.1f} 铜板。", "ALL")


def action_exchange_ore(country, direction, n=1):
    """矿料兑换：2铜⇄1银，10银⇄1金。免费即时。"""
    p = players[country]
    if p.get("abdicated"):
        push_event("❌ 已禅让大位，只能旁观。", country)
        return
    if not p.get("capital") or p["capital"] == "未定都":
        push_event("❌ 请先定都——点你的城 →【设为都城】，定都后才能操作。", country)
        return
    spec = ORE_EXCHANGE.get(direction)
    n = max(0, int(n or 0))
    if not spec or p.get("eliminated") or not n:
        return
    (fk, fn), (tk, tn) = spec
    ore = p.setdefault("ore", {})
    cost, got = fn * n, tn * n
    if ore.get(fk, 0) < cost:
        push_event(f"❌ {ORE_NAMES[fk]}不足，兑 {tn * n} 需 {cost}。", country)
        return
    ore[fk] -= cost
    if ore[fk] <= 0:
        ore.pop(fk, None)
    ore[tk] = ore.get(tk, 0) + got
    push_event(f"⚖️ {country} 兑换：{ORE_NAMES[fk]}×{cost} → {ORE_NAMES[tk]}×{got}。", country)


def action_destroy_bridge(country, bridge_id):
    """拆除自己国家的桥。"""
    p = players[country]
    if p.get("abdicated"):
        push_event("❌ 已禅让大位，只能旁观。", country)
        return
    if not p.get("capital") or p["capital"] == "未定都":
        push_event("❌ 请先定都——点你的城 →【设为都城】，定都后才能操作。", country)
        return
    if p.get("eliminated") or p["ap"] < 1:
        push_event("❌ 当前无法拆桥。", country)
        return
    br = next((b for b in bridges if b["id"] == bridge_id), None)
    if not br:
        push_event("❌ 桥已不存在。", country)
        return
    if br["country"] != country:
        push_event("❌ 只能拆除本国建造的桥。", country)
        return
    p["ap"] -= 1
    bridges.remove(br)
    push_event(f"🧨 {p['guohao']}·{country} 拆除了【{br['name']}】。", "ALL")


def action_ally_offer(country, target):
    """发出结盟请求；若对方已向我方发过请求则直接结成同盟。"""
    p = players[country]
    if p.get("abdicated"):
        push_event("❌ 已禅让大位，只能旁观。", country)
        return
    if not p.get("capital") or p["capital"] == "未定都":
        push_event("❌ 请先定都——点你的城 →【设为都城】，定都后才能操作。", country)
        return
    target = (target or "").strip()
    tp = players.get(target)
    if p.get("eliminated") or not tp or tp.get("eliminated") or target == country:
        return
    if allied(country, target):
        push_event(f"❌ 你与 {target} 已是同盟。", country)
        return
    if next((o for o in ally_offers if o["from"] == target and o["to"] == country), None):
        # 对方已请求 → 互相同意，结盟成功
        ally_offers[:] = [o for o in ally_offers if not (o["from"] == target and o["to"] == country)]
        p.setdefault("allies", []).append(target)
        tp.setdefault("allies", []).append(country)
        truces[:] = [t for t in truces if {t["a"], t["b"]} != {country, target}]
        push_event(f"🤝 {country} 与 {target} 结为同盟！互不攻击，共享探索视野，可互相驰援。", "ALL")
        return
    if next((o for o in ally_offers if o["from"] == country and o["to"] == target), None):
        push_event("❌ 已向该国发出过结盟请求。", country)
        return
    ally_offers.append({"from": country, "to": target, "ts": _now()})
    push_event(f"📜 {country} 向你发出结盟请求，到【外交】面板接受或拒绝。", target)


def action_ally_accept(country, target):
    target = (target or "").strip()
    tp = players.get(target)
    o = next((o for o in ally_offers if o["from"] == target and o["to"] == country), None)
    if not o or not tp or tp.get("eliminated"):
        push_event("❌ 没有该国的结盟请求。", country)
        return
    ally_offers.remove(o)
    players[country].setdefault("allies", []).append(target)
    tp.setdefault("allies", []).append(country)
    truces[:] = [t for t in truces if {t["a"], t["b"]} != {country, target}]
    push_event(f"🤝 {country} 与 {target} 结为同盟！互不攻击，共享探索视野。", "ALL")


def action_ally_refuse(country, target):
    target = (target or "").strip()
    o = next((o for o in ally_offers if o["from"] == target and o["to"] == country), None)
    if o:
        ally_offers.remove(o)
        push_event(f"📜 {country} 拒绝了你的结盟请求。", target)


def action_ally_break(country, target):
    target = (target or "").strip()
    p = players[country]
    if p.get("abdicated"):
        push_event("❌ 已禅让大位，只能旁观。", country)
        return
    if not p.get("capital") or p["capital"] == "未定都":
        push_event("❌ 请先定都——点你的城 →【设为都城】，定都后才能操作。", country)
        return
    if target not in p.get("allies", []):
        return
    p["allies"].remove(target)
    if country in players.get(target, {}).get("allies", []):
        players[target]["allies"].remove(country)
    # 给对方发通知（payload 持久下发，离线者上线也能收到）
    notes = players[target].setdefault("notices", [])
    notes.append({"kind": "ally_broken", "from": country, "ts": _now()})
    del notes[:-20]
    push_event(f"💔 {country} 撕毁了与 {target} 的同盟！", "ALL")


def action_truce_offer(country, target, hours=12):
    """停战协议：双方互不攻击，持续 hours 小时（默认 12）。对方也提议即生效。"""
    p = players[country]
    if p.get("abdicated"):
        push_event("❌ 已禅让大位，只能旁观。", country)
        return
    if not p.get("capital") or p["capital"] == "未定都":
        push_event("❌ 请先定都——点你的城 →【设为都城】，定都后才能操作。", country)
        return
    target = (target or "").strip()
    tp = players.get(target)
    if p.get("eliminated") or not tp or tp.get("eliminated") or target == country:
        return
    if allied(country, target):
        push_event("❌ 同盟之间无需停战。", country)
        return
    if truced(country, target):
        push_event(f"❌ 与 {target} 已在停战期内。", country)
        return
    hours = max(1, min(72, int(hours or 12)))
    o = next((o for o in truce_offers if o["from"] == target and o["to"] == country), None)
    if o:
        truce_offers.remove(o)
        until = _now() + min(hours, o["hours"]) * 3600
        truces.append({"a": country, "b": target, "until": until})
        push_event(f"🕊️ {country} 与 {target} 达成停战协议，{int((until - _now()) / 3600)} 小时内互不攻击！", "ALL")
        return
    if next((o for o in truce_offers if o["from"] == country and o["to"] == target), None):
        push_event("❌ 已向该国发出过停战请求。", country)
        return
    truce_offers.append({"from": country, "to": target, "ts": _now(), "hours": hours})
    push_event(f"🕊️ {country} 提议停战 {hours} 小时，到【外交】面板接受或拒绝。", target)


def action_truce_accept(country, target):
    target = (target or "").strip()
    o = next((o for o in truce_offers if o["from"] == target and o["to"] == country), None)
    if not o:
        push_event("❌ 没有该国的停战请求。", country)
        return
    truce_offers.remove(o)
    until = _now() + o["hours"] * 3600
    truces.append({"a": country, "b": target, "until": until})
    push_event(f"🕊️ {country} 与 {target} 达成停战协议，{o['hours']} 小时内互不攻击！", "ALL")


def action_truce_refuse(country, target):
    target = (target or "").strip()
    o = next((o for o in truce_offers if o["from"] == target and o["to"] == country), None)
    if o:
        truce_offers.remove(o)
        push_event(f"🕊️ {country} 拒绝了你的停战提议。", target)


GIFT_KEYS = ["copper", "silver", "gold", "stone", "diamond"]


def action_gift(country, target, bing=0, liang=0, ore=None):
    """同盟互送：兵、粮、铜/银/金板、矿仓矿物。免费即时到账。"""
    p = players[country]
    if p.get("abdicated"):
        push_event("❌ 已禅让大位，只能旁观。", country)
        return
    if not p.get("capital") or p["capital"] == "未定都":
        push_event("❌ 请先定都——点你的城 →【设为都城】，定都后才能操作。", country)
        return
    target = (target or "").strip()
    tp = players.get(target)
    if p.get("eliminated") or not tp or tp.get("eliminated"):
        return
    if not allied(country, target):
        push_event("❌ 只能赠送给同盟国。", country)
        return
    bing = max(0, int(bing or 0))
    liang = max(0, int(liang or 0))
    ore = ore or {}
    give = {k: max(0, int(ore.get(k, 0) or 0)) for k in GIFT_KEYS}
    if not bing and not liang and not any(give.values()):
        push_event("❌ 没有填写要赠送的东西。", country)
        return
    pore = p.setdefault("ore", {})
    for k, v in give.items():
        if pore.get(k, 0) < v:
            push_event(f"❌ {ORE_NAMES[k]}不足。", country)
            return
    if p["bing"] < bing or p["liang"] < liang:
        push_event("❌ 兵或粮不足。", country)
        return
    for k, v in give.items():
        if v:
            pore[k] = pore.get(k, 0) - v
            if pore[k] <= 0:
                del pore[k]
    p["bing"] -= bing
    p["liang"] -= liang
    tore = tp.setdefault("ore", {})
    parts = []
    for k, v in give.items():
        if v:
            tore[k] = tore.get(k, 0) + v
            parts.append(f"{ORE_NAMES[k]}×{v}")
    tp["bing"] += bing
    tp["liang"] += liang
    if bing:
        parts.append(f"兵 {bing:,}")
    if liang:
        parts.append(f"粮 {liang:,}")
    push_event(f"🎁 {country} 赠予你：{'、'.join(parts)}。", target)
    push_event(f"🎁 已赠予 {target}：{'、'.join(parts)}。", country)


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
                "isGranary": city == (info.get("granary") or info.get("capital")),
                "lv": city_levels.get(city, 1),
                "bing": info["bing"],
                "color": color,
                "x": pos["x"],
                "z": pos["z"],
            })
    # 建造中的城池：工地节点
    for t in pending:
        if t["kind"] == "build_city" and t["country"] in players:
            info = players[t["country"]]
            if info.get("eliminated"):
                continue
            d = t["data"]
            nodes.append({
                "country": t["country"],
                "guohao": info["guohao"],
                "title": info["title"],
                "city": d["city"],
                "isCapital": False,
                "building": True,
                "bing": 0,
                "color": info.get("color", "#3b82f6"),
                "x": d["x"],
                "z": d["z"],
            })
    return nodes


def build_board():
    """国力榜：等级合计×100 + 兵力/100；附战绩与在线状态。"""
    rows = []
    for c, info in players.items():
        if info.get("eliminated"):
            continue
        score = sum(city_levels.get(ct, 1) for ct in info["cities"]) * 100 + int(info["bing"] / 100)
        rows.append({
            "country": c, "guohao": info["guohao"], "title": info["title"],
            "cities": len(info["cities"]), "bing": info["bing"],
            "wins": info.get("wins", 0), "kills": info.get("kills", 0),
            "online": is_online(c), "score": score,
        })
    rows.sort(key=lambda r: -r["score"])
    return rows


def build_state_payload(tok):
    # 行军结束后轨迹再留 30 秒
    live_trails = [
        t for t in march_trails
        if not t.get("dur") or _now() - t.get("start", 0) < t["dur"] + 30
    ]
    # 进行中的行军/迁都车队：地图上可看到实时位置
    convoys = []
    for t in pending:
        if t["kind"] not in ("march", "move_capital"):
            continue
        d = t["data"]
        info = players.get(t["country"], {})
        convoys.append({
            "id": t["id"],
            "kind": t["kind"],
            "country": t["country"],
            "guohao": info.get("guohao", ""),
            "color": info.get("color", "#3b82f6"),
            "fromX": d.get("fromX", 0), "fromZ": d.get("fromZ", 0),
            "toX": d.get("toX", 0), "toZ": d.get("toZ", 0),
            "via": d.get("via", []),
            "start": t["start"], "dur": t["finish"] - t["start"],
            "bing": d.get("send_bing"),
            "liang": d.get("send_liang"),
            "targetCity": d.get("target_city") or d.get("target"),
        })
    # 追捕军：位置由 cx/cz 实时坐标下发
    for t in pending:
        if t["kind"] != "chase":
            continue
        d = t["data"]
        info = players.get(t["country"], {})
        convoys.append({
            "id": t["id"], "kind": "chase", "country": t["country"],
            "guohao": info.get("guohao", ""), "color": info.get("color", "#a855f7"),
            "fromX": d.get("fromX", 0), "fromZ": d.get("fromZ", 0),
            "toX": d.get("cx", 0), "toZ": d.get("cz", 0), "via": [],
            "px": d.get("cx"), "pz": d.get("cz"),
            "start": t["start"], "dur": t["finish"] - t["start"],
            "bing": d.get("send_bing"), "liang": d.get("send_liang"), "targetCity": "追捕",
        })
    mines_out = []
    sieges_out = []
    for s in sieges:
        ainfo = players.get(s["attacker"], {})
        tpos = players.get(s["target_c"], {}).get("city_positions", {}).get(s["city"], {"x": 0, "z": 0})
        sieges_out.append({
            "id": s["id"], "attacker": s["attacker"], "guohao": ainfo.get("guohao", ""),
            "color": ainfo.get("color", "#ef4444"), "target_c": s["target_c"],
            "city": s["city"], "x": tpos["x"], "z": tpos["z"],
            "atk": int(s["atk"]), "send_bing": s["send_bing"], "send_liang": s["send_liang"],
            "start": s["start"], "end": s["end"],
        })
        convoys.append({
            "id": s["id"], "kind": "siege", "country": s["attacker"],
            "guohao": ainfo.get("guohao", ""), "color": ainfo.get("color", "#ef4444"),
            "fromX": tpos["x"], "fromZ": tpos["z"], "toX": tpos["x"], "toZ": tpos["z"],
            "via": [], "start": s["start"], "dur": s["end"] - s["start"],
            "bing": s["send_bing"], "liang": s["send_liang"], "targetCity": s["city"],
        })
    for m in mines:
        info = players.get(m["country"], {})
        mines_out.append({
            "id": m["id"], "country": m["country"], "guohao": info.get("guohao", ""),
            "color": info.get("color", "#f59e0b"),
            "fromX": m["fromX"], "fromZ": m["fromZ"], "x": m["x"], "z": m["z"],
            "via": m.get("via", []),
            "phase": m["phase"], "miners": m["miners"],
            "start": m["start"], "dur": m["dur"], "workSecs": MINE_WORK_SECS,
            "workEnd": m.get("work_end"), "lootTotal": sum(m["loot"].values()),
        })
    c = tokens.get(tok)
    if not tok or not c or c not in players:
        return {
            "ok": True,
            "registered": False,
            "day": day,
            "eventSeq": event_seq,
            "nodes": build_scene_nodes(),
            "trails": live_trails,
            "convoys": convoys,
            "mines": mines_out,
            "sieges": sieges_out,
            "bridges": bridges,
            "board": build_board(),
            "era": {"kind": era["kind"], "label": era_label(),
                    "dynasty": era.get("dynasty"), "guohao": era.get("dynasty_guohao")},
            "clock": _clock_payload(), "v": DEPLOY_V,
            "eraHistory": era_history[-200:],
            "logs": [e for e in event_logs if e["target"] == "ALL"][-30:],
        }

    p = players[c]
    # 战争迷雾：探索集 = 自己 + 同盟共享（共享视野含盟友点亮的区域）
    shared = set(p.get("explored", {}).keys())
    for a in p.get("allies", []):
        shared.update(players.get(a, {}).get("explored", {}).keys())
    sig = (p.get("exp_gen", 0), len(shared))
    if _exp_sig.get(tok) != sig:
        _exp_sig[tok] = sig
        explored_out = list(shared)
    else:
        explored_out = None
    enemies = [
        {"country": oc, "guohao": info["guohao"], "cities": list(info["cities"]),
         "online": is_online(oc), "newbie": newbie_left(oc),
         "allied": allied(c, oc), "truced": truced(c, oc)}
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
            "eliminated": bool(p.get("eliminated")),
            "capital": p["capital"] or "未定都",
            "granary": p.get("granary") or p.get("capital") or "未定",
            "bing": p["bing"],
            "money": money_value(p),
            "liang": p["liang"],
            "ore": p.get("ore", {}),
            "besieged": bool(next((s for s in sieges if s["target_c"] == c), None)),
            "allies": p.get("allies", []),
            "notices": p.get("notices", []),
            "weapon": p.get("weapon", 1),
        },
        "enemies": enemies,
        "diplomacy": {
            "allyIn": [o["from"] for o in ally_offers if o["to"] == c],
            "allyOut": [o["to"] for o in ally_offers if o["from"] == c],
            "truceIn": [{"from": o["from"], "hours": o["hours"]} for o in truce_offers if o["to"] == c],
            "truceOut": [o["to"] for o in truce_offers if o["from"] == c],
            "truces": [
                {"a": t["a"], "b": t["b"], "eta": max(0, int(t["until"] - _now()))}
                for t in truces if t["until"] > _now() and c in (t["a"], t["b"])
            ],
        },
        "explored": explored_out,
        "board": build_board(),
        "era": {"kind": era["kind"], "label": era_label(),
                "dynasty": era.get("dynasty"), "guohao": era.get("dynasty_guohao")},
        "clock": _clock_payload(), "v": DEPLOY_V,
        "eraHistory": era_history[-200:],
        "nodes": build_scene_nodes(),
        "trails": live_trails,
        "convoys": convoys,
        "mines": mines_out,
        "sieges": sieges_out,
        "bridges": bridges,
        "pending": [
            {"kind": t["kind"], "eta": max(0, int(t["finish"] - _now())), "data": t["data"]}
            for t in pending if t["country"] == c
        ],
        "logs": [e for e in event_logs if e["target"] == "ALL" or e["target"] == c][-30:],
    }
