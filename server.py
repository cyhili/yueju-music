# -*- coding: utf-8 -*-
"""
在线音乐聚合播放器 · 本地服务端
- 同时搜索多个公开音乐源（酷我 / 网易云），合并去重
- 取播放地址时按"本曲源 -> 其他源同名曲"顺序自动回退，只要网上一处可用就能播
- /stream 代理音频流，支持 Range 拖动进度，规避跳域与防盗链
仅使用 Python 标准库，无需安装任何依赖。
"""
import ast
import base64
import json
import os
import random
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = "127.0.0.1"
BASE_PORT = 8088
ROOT = os.path.dirname(os.path.abspath(__file__))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

SEARCH_CACHE = {}
SEARCH_TTL = 600
URL_CACHE = {}
URL_TTL = 1800
LOCK = threading.Lock()
POOL = ThreadPoolExecutor(max_workers=12)


# ----------------------------------------------------------------- 基础工具
def http_get(url, referer=None, timeout=10, headers=None):
    h = {"User-Agent": UA, "Accept": "*/*"}
    if referer:
        h["Referer"] = referer
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def text_of(raw):
    for enc in ("utf-8", "gbk", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "ignore")


def clean(s):
    if s is None:
        return ""
    s = str(s).replace("&nbsp;", " ").replace("\xa0", " ")
    s = s.replace("\\u0026", "&").replace("\\", "")
    s = re.sub(r"<[^>]+>", "", s)
    return re.sub(r"\s+", " ", s).strip()


def norm(s):
    """用于同名匹配的归一化"""
    s = clean(s).lower()
    s = re.sub(r"[（(【\[].*?[)）】\]]", "", s)
    s = re.sub(r"[\s\-_·,，.。!！?？'\"、“”‘’/]+", "", s)
    return s


def cache_get(store, key, ttl):
    with LOCK:
        item = store.get(key)
    if item and time.time() - item[0] < ttl:
        return item[1]
    return None


def cache_put(store, key, value):
    with LOCK:
        store[key] = (time.time(), value)
        if len(store) > 800:
            for k in list(store)[:200]:
                store.pop(k, None)


# ----------------------------------------------------------------- 源：酷我
def kuwo_search(kw, limit=30):
    url = ("https://search.kuwo.cn/r.s?all=%s&ft=music&itemset=web_2013&client=kt"
           "&pn=0&rn=%d&rformat=json&encoding=utf8" % (urllib.parse.quote(kw), limit))
    raw = text_of(http_get(url, "https://www.kuwo.cn/"))
    try:
        data = ast.literal_eval(raw)
    except Exception:
        data = json.loads(raw.replace("'", '"'))
    out = []
    for it in data.get("abslist") or []:
        rid = str(it.get("DC_TARGETID") or "").strip()
        if not rid:
            continue
        try:
            dur = int(it.get("DURATION") or 0)
        except Exception:
            dur = 0
        out.append({
            "source": "kuwo",
            "id": rid,
            "title": clean(it.get("SONGNAME")),
            "artist": clean(it.get("ARTIST")).replace("&", " / "),
            "album": clean(it.get("ALBUM")),
            "duration": dur,
            "cover": "",
            "formats": clean(it.get("FORMATS")),
            "free": str(it.get("tpay", "")).strip() == "0",   # tpay=0 才是完整可播
        })
    return out


def kuwo_url(sid):
    for fmt in ("mp3", "aac"):
        url = ("https://antiserver.kuwo.cn/anti.s?type=convert_url3&rid=MUSIC_%s"
               "&format=%s&response=url" % (sid, fmt))
        try:
            j = json.loads(text_of(http_get(url, "https://www.kuwo.cn/")))
            u = (j.get("url") or "").strip()
            if u.startswith("http"):
                return u.replace("http://", "https://", 1)
        except Exception:
            continue
    return None


# --------------------------------------------------------------- 源：网易云
def netease_search(kw, limit=30):
    url = ("https://music.163.com/api/search/get/web?s=%s&type=1&offset=0&limit=%d"
           % (urllib.parse.quote(kw), limit))
    j = json.loads(text_of(http_get(url, "https://music.163.com/")))
    out = []
    for s in ((j.get("result") or {}).get("songs") or []):
        art = s.get("artists") or s.get("ar") or []
        alb = s.get("album") or s.get("al") or {}
        out.append({
            "source": "netease",
            "id": str(s.get("id")),
            "title": clean(s.get("name")),
            "artist": " / ".join(clean(a.get("name")) for a in art if a.get("name")),
            "album": clean(alb.get("name")),
            "duration": int((s.get("duration") or 0) / 1000),
            "cover": clean(alb.get("picUrl")),
            "formats": "",
        })
    return out


def netease_url(sid):
    url = ("https://music.163.com/api/song/enhance/player/url?ids=%s&br=320000"
           % urllib.parse.quote("[%s]" % sid))
    j = json.loads(text_of(http_get(url, "https://music.163.com/")))
    for d in j.get("data") or []:
        u = (d.get("url") or "").strip()
        if u.startswith("http") and d.get("code") == 200:
            return u.replace("http://", "https://", 1)
    return None


SOURCES = {
    "kuwo": {"name": "酷我", "search": kuwo_search, "url": kuwo_url,
             "referer": "https://www.kuwo.cn/"},
    "netease": {"name": "网易云", "search": netease_search, "url": netease_url,
                "referer": "https://music.163.com/"},
}

# ------------------------------------------------------------------ 标签频道
# bang：直接读酷我榜单（同类音乐，最稳）；search：关键词聚合（补榜单没有的曲风）
TAGS = [
    {"key": "pop", "name": "流行热歌", "emoji": "🔥", "type": "bang", "ref": "93", "kw": ["流行热歌", "热门流行"]},
    {"key": "new", "name": "新歌速递", "emoji": "🆕", "type": "bang", "ref": "17", "kw": ["新歌", "新歌推荐"]},
    {"key": "rise", "name": "飙升榜", "emoji": "📈", "type": "bang", "ref": "93", "kw": ["热门歌曲"]},
    {"key": "trend", "name": "流行趋势", "emoji": "📊", "type": "bang", "ref": "187", "kw": ["流行歌曲"]},
    {"key": "old", "name": "怀旧经典", "emoji": "📻", "type": "bang", "ref": "26", "kw": ["经典老歌", "怀旧金曲", "老歌"]},
    {"key": "douyin", "name": "抖音热歌", "emoji": "🎬",
     "type": "bang", "ref": "299", "refs": ["299", "153"],
     "kw": ["抖音热歌", "抖音 热播", "抖音 翻唱", "抖音 卡点", "抖音神曲"]},
    {"key": "review", "name": "热评共鸣", "emoji": "💬", "type": "bang", "ref": "284", "kw": ["热门歌曲", "情歌"]},
    {"key": "ktv", "name": "KTV必点", "emoji": "🎤", "type": "bang", "ref": "25", "kw": ["KTV必点", "KTV 热唱"]},
    {"key": "guofeng", "name": "古风国风", "emoji": "🏮", "type": "bang", "ref": "278", "kw": ["古风", "国风"]},
    {"key": "edm", "name": "电音派对", "emoji": "🎛", "type": "bang", "ref": "105", "kw": ["电音", "DJ 舞曲"]},
    {"key": "car", "name": "车载嗨曲", "emoji": "🚗", "type": "bang", "ref": "296", "kw": ["车载音乐", "车载嗨曲"]},
    {"key": "run", "name": "跑步健身", "emoji": "🏃", "type": "bang", "ref": "297", "kw": ["跑步必听", "健身 燃"]},
    {"key": "sleep", "name": "哄睡轻音乐", "emoji": "🌙", "type": "bang", "ref": "295", "kw": ["轻音乐 助眠", "纯音乐"]},
    {"key": "acg", "name": "二次元ACG", "emoji": "🌸", "type": "bang", "ref": "290", "kw": ["二次元", "动漫 歌曲"]},
    {"key": "folk", "name": "民谣", "emoji": "🎸", "type": "search", "kw": ["民谣", "民谣歌曲"]},
    {"key": "rock", "name": "摇滚", "emoji": "🤘", "type": "search", "kw": ["摇滚乐", "华语摇滚", "经典摇滚"]},
    {"key": "rap", "name": "说唱", "emoji": "🎧", "type": "search", "kw": ["说唱歌曲", "中文说唱"]},
    {"key": "cantonese", "name": "粤语金曲", "emoji": "🌆", "type": "search", "kw": ["粤语金曲", "怀旧粤语"]},
]
TAG_MAP = {t["key"]: t for t in TAGS}
CHANNEL_CACHE = {}
CHANNEL_TTL = 600                      # 频道数据 10 分钟后自动重取，保证榜单是新的
HISTORY_FILE = os.path.join(ROOT, "history.json")


def kuwo_bang(bid, limit=300):
    """酷我榜单曲目（含是否免费完整可播）"""
    url = ("http://kbangserver.kuwo.cn/ksong.s?from=pc&fmt=json&pn=0&rn=%d"
           "&type=bang&data=content&id=%s&show_copyright_off=0" % (limit, bid))
    j = json.loads(text_of(http_get(url, "https://www.kuwo.cn/", timeout=15)))
    out = []
    for it in j.get("musiclist") or []:
        sid = str(it.get("id") or "").strip()
        name = clean(it.get("name"))
        if not sid or not name:
            continue
        try:
            dur = int(it.get("song_duration") or 0)   # duration 字段是脏值，用 song_duration
        except Exception:
            dur = 0
        if dur < 20:
            dur = 0
        out.append({
            "source": "kuwo", "id": sid, "title": name,
            "artist": clean(it.get("artist")).replace("&", " / "),
            "album": clean(it.get("album")), "duration": dur,
            "cover": "", "formats": "",
            "free": str(it.get("tpay", "")).strip() == "0",
        })
    return {"name": clean(j.get("name")), "items": out}


def _dedupe(items, cap=60):
    seen, out = set(), []
    for it in items:
        k = norm(it["title"]) + "|" + norm((it.get("artist") or "").split(" / ")[0])
        if k in seen:
            continue
        seen.add(k)
        out.append(it)
        if len(out) >= cap:
            break
    return out


def kuwo_seed_fill(seeds, keep=20):
    """榜单里 VIP 曲目只有 11 秒试听：用曲名去搜同名的免费版/现场/翻唱版顶替"""
    out = []

    def one(it):
        nt = norm(it["title"])
        queries = [it["title"] + " " + (it.get("artist") or "").split(" / ")[0], it["title"]]
        for kw in queries:
            try:
                rows = kuwo_search(kw, 8)
            except Exception:
                continue
            for r in rows:
                if not r.get("free"):
                    continue
                lowt = clean(r["title"])
                if "伴奏" in lowt or "片段" in lowt or "试听" in lowt:
                    continue
                rt = norm(r["title"])
                if nt and (rt == nt or nt in rt or rt in nt):
                    return [r]
        return []

    with ThreadPoolExecutor(max_workers=8) as ex:
        for rows in ex.map(one, seeds[:keep]):
            out.extend(rows)
    return out


def rotate_pick(pool, limit):
    """池子比目标长时：热度最高的几首固定，其余随机抽，刷新时不会永远同一批"""
    if len(pool) <= limit:
        return pool
    keep_n = min(6, max(1, limit // 3))
    head = pool[:keep_n]
    rest = pool[keep_n:]
    random.shuffle(rest)
    return head + rest[:limit - keep_n]


def do_channel(key, limit=60, refresh=False):
    """标签频道：榜单 + 关键词聚合 + VIP 曲目免费版补位，只出能完整播放的曲目"""
    tag = TAG_MAP.get(key)
    if not tag:
        raise KeyError("未知标签")
    ck = "%s|%d" % (key, limit)
    hit = None if refresh else cache_get(CHANNEL_CACHE, ck, CHANNEL_TTL)
    if hit:
        return hit

    cands, vip_seeds = [], []
    if tag["type"] == "search":
        # 曲风关键词直搜（不走相关性过滤，那会把这些歌全部筛掉）
        kws = tag.get("kw") or []
        futs = [POOL.submit(kuwo_search, kw, 40) for kw in kws]
        for f in futs:
            try:
                cands.extend([x for x in f.result(timeout=20) if x.get("free")])
            except Exception:
                continue
    else:
        jobs, slots = {}, []
        refs = tag.get("refs") or ([tag["ref"]] if tag.get("ref") else [])
        for i, rid in enumerate(refs):           # 多个榜一起上，池子更大
            slot = "bang%d" % i
            jobs[slot] = POOL.submit(kuwo_bang, rid, 300)
            slots.append(slot)
        kws = tag.get("kw") or []
        if isinstance(kws, str):
            kws = [kws]
        for i, kw in enumerate(kws[:5]):
            slot = "kw%d" % i
            jobs[slot] = POOL.submit(do_search, kw, 50)
            slots.append(slot)
        # 榜单免费曲通常很少，先榜单后关键词搜索补齐
        for slot in slots:
            f = jobs.get(slot)
            if not f:
                continue
            try:
                r = f.result(timeout=25)
                rows = r["items"] if isinstance(r, dict) else r
                for x in rows:
                    if x.get("free"):
                        cands.append(x)
                    else:
                        vip_seeds.append(x)
            except Exception:
                continue

    def q(x):
        low = clean(x.get("title")).lower()
        s = 0
        for w in ("伴奏", "cover", "翻唱", "dj", "伴唱", "片段", "铃声", "版）", "版)"):
            if w in low:
                s += 1
        return s

    cands.sort(key=q)          # 稳定的轻量排序：各种改编/翻唱版本往后放

    # 先凑够两倍目标的候选池，再按 6 固定 + 其余轮换 挑出这一批
    pool = _dedupe(cands, limit * 2)
    if len(pool) < limit * 2 and vip_seeds:
        need = limit * 2 - len(pool)
        try:
            pool = _dedupe(pool + kuwo_seed_fill(vip_seeds, keep=min(80, need)), limit * 2)
        except Exception:
            pass
    items = rotate_pick(pool, limit)

    res = {"key": key, "name": tag["name"], "emoji": tag["emoji"],
           "total": len(items), "items": items,
           "ts": int(time.time())}
    cache_put(CHANNEL_CACHE, ck, res)
    return res


# --------------------------------------------------------- 收听记录 + 推荐
def load_history():
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, list) else []
    except Exception:
        return []


def save_history(rows):
    try:
        with open(HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump(rows[-600:], f, ensure_ascii=False)
    except Exception:
        pass


def _top(d, n):
    return [k for k, _ in sorted(d.items(), key=lambda x: (-x[1], x[0]))[:n]]


def summarize_history(rows=None):
    """从收听记录里归纳口味：常听标签、常听歌手、常用源"""
    rows = load_history() if rows is None else rows
    tags, artists, srcs = {}, {}, {}
    for r in rows:
        t = (r.get("tag") or "").strip()
        if t and t != "__rec":
            tags[t] = tags.get(t, 0) + 1
        # 「为你推荐」里听到的歌不再反过来当作口味来源，避免越推越偏
        if t != "__rec":
            for a in (r.get("artist") or "").split(" / "):
                a = a.strip()
                if a:
                    artists[a] = artists.get(a, 0) + 1
        s = r.get("source") or ""
        if s:
            srcs[s] = srcs.get(s, 0) + 1
    return {"total": len(rows), "tags": _top(tags, 4),
            "artists": _top(artists, 5), "sources": _top(srcs, 3)}


def record_play(item, tag=""):
    rows = load_history()
    rows.append({"source": item.get("source") or "", "title": item.get("title") or "",
                 "artist": item.get("artist") or "", "tag": tag or "",
                 "ts": int(time.time())})
    if len(rows) > 600:
        rows = rows[-600:]
    save_history(rows)
    return summarize_history(rows)


def do_recommend(limit=40, refresh=False):
    """根据常听类型自动出歌单：常听标签频道取样 + 常听歌手搜索，并剔除已听过的"""
    ck = "rec|%d" % limit
    hit = None if refresh else cache_get(CHANNEL_CACHE, ck, 300)
    if hit:
        return hit

    prof = summarize_history()
    names = {t["key"]: t["name"] for t in TAGS}
    played = set()
    for r in load_history():
        played.add(norm(r.get("title")) + "|" +
                   norm((r.get("artist") or "").split(" / ")[0]))

    JUNK = ("伴奏", "片段", "试听", "铃声")

    def ok(x):
        low = clean(x.get("title")).lower()
        return not any(w in low for w in JUNK)

    groups, basis = [], []
    tag_keys = [k for k in prof["tags"] if k in TAG_MAP]
    if tag_keys:
        futs = [(k, POOL.submit(do_channel, k, 24)) for k in tag_keys[:3]]
        for k, f in futs:
            try:
                rows = (f.result(timeout=35) or {}).get("items") or []
            except Exception:
                rows = []
            groups.append([x for x in rows if ok(x)][::2][:12])
            basis.append("常听「%s」" % names.get(k, k))

    for a in prof["artists"][:3]:
        try:
            rows = POOL.submit(kuwo_search, a, 24).result(timeout=25) or []
        except Exception:
            rows = []
        groups.append([r for r in rows if r.get("free") and ok(r)][:6])
        basis.append("常听 %s" % a)

    if not any(groups):
        for k in ("pop", "douyin", "old"):
            try:
                rows = (do_channel(k, 20) or {}).get("items") or []
            except Exception:
                rows = []
            groups.append([x for x in rows if ok(x)][::2][:10])
        basis = ["还没有收听记录，先给你热门混合"]

    # 各组轮流取一首，避免整段都是同一个标签或同一个歌手
    pool, step = [], 0
    while any(len(g) > step for g in groups):
        for g in groups:
            if len(g) > step:
                pool.append(g[step])
        step += 1

    def pk(x):
        return norm(x["title"]) + "|" + norm((x.get("artist") or "").split(" / ")[0])

    fresh = [x for x in pool if pk(x) not in played]
    items = _dedupe(fresh if len(fresh) >= 8 else pool, limit)
    # 同一首歌的各种翻唱/改编只留第一首，避免整张歌单都是同一首
    seen_t, uniq = set(), []
    for x in items:
        nt = norm(x["title"])
        if nt in seen_t:
            continue
        seen_t.add(nt)
        uniq.append(x)
    items = uniq
    res = {"key": "__rec", "name": "为你推荐", "emoji": "✨",
           "total": len(items), "items": items, "based_on": basis,
           "profile": prof, "ts": int(time.time()), "cached": bool(hit)}
    cache_put(CHANNEL_CACHE, ck, res)
    return res


# ------------------------------------------------------------------- 业务层
def do_search(kw, limit=30, only=None):
    key = "%s|%s|%s" % (kw, limit, only or "")
    hit = cache_get(SEARCH_CACHE, key, SEARCH_TTL)
    if hit:
        return hit

    wanted = [s for s in SOURCES if not only or s == only]
    t0 = time.time()
    futures = {s: POOL.submit(SOURCES[s]["search"], kw, limit) for s in wanted}
    items, stats = [], {}
    for s, fut in futures.items():
        try:
            rows = fut.result(timeout=15)
            stats[s] = {"name": SOURCES[s]["name"], "count": len(rows),
                        "ms": int((time.time() - t0) * 1000)}
        except Exception as e:
            rows = []
            stats[s] = {"name": SOURCES[s]["name"], "count": 0, "ms": 0,
                        "error": str(e)[:80]}
        items.extend(rows)

    # 跳源合并：同一首歌（标题+歌手归一相同）只保留一条，其余记为备用源
    merged, order = {}, []
    for it in items:
        k = (norm(it["title"]), norm(it["artist"].split(" / ")[0]))
        if k in merged:
            merged[k]["alt"].append(SOURCES[it["source"]]["name"])
            continue
        it = dict(it)
        it["alt"] = []
        merged[k] = it
        order.append(k)

    # 排序打分：标题越贴近关键词越前，伴奏/DJ/翻唱等衍生版本后置
    nk = norm(kw)
    BAD = ("伴奏", "ktv", "dj版", "remix", "纯音乐", "翻唱", "铃声", "抖音", "cover", "钢琴", "片段")
    def score(it):
        nt = norm(it["title"])
        s = 0 if nt == nk else (1 if nt.startswith(nk) else 2)
        low = clean(it["title"]).lower()
        s += sum(1 for w in BAD if w in low)
        if not it["artist"]:
            s += 1
        if it.get("duration") and it["duration"] < 90:   # 十几秒的片段不值得优先
            s += 2
        if it.get("free") is False:                      # 酷我 VIP 只给 11 秒试听，后置
            s += 3
        return s

    # 相关性过滤：标题或歌手要真的沾边，丢掉源里的模糊匹配
    def relevant(k):
        nt, na = k
        return (nk and (nk in nt or nk in na)) or (nt and nt in nk)

    uniq = sorted((merged[k] for k in order if relevant(k)), key=score)
    if not uniq:                       # 过滤太狠时退回原始合并结果
        uniq = sorted((merged[k] for k in order), key=score)

    result = {"keyword": kw, "total": len(uniq), "items": uniq, "stats": stats}
    cache_put(SEARCH_CACHE, key, result)
    return result


def resolve_url(item):
    """本曲源直链 -> 失败则跳源找同名可播版本"""
    key = "%s|%s|%s|%s" % (item.get("source"), item.get("id"),
                           item.get("title"), item.get("artist"))
    hit = cache_get(URL_CACHE, key, URL_TTL)
    if hit:
        return hit

    tried = []
    src = item.get("source")
    order = [src] + [s for s in SOURCES if s != src]

    for s in order:
        cfg = SOURCES.get(s)
        if not cfg:
            continue
        if s == src:
            sid = item.get("id")
            if not sid:
                continue
            try:
                u = cfg["url"](sid)
            except Exception as e:
                tried.append("%s:%s" % (s, str(e)[:40]))
                u = None
            if u:
                res = {"ok": True, "url": u, "via": s, "via_name": cfg["name"],
                       "title": item.get("title"), "artist": item.get("artist"),
                       "falls": tried}
                cache_put(URL_CACHE, key, res)
                return res
            tried.append("%s:无直链" % cfg["name"])
        else:
            # 其他源按 标题+歌手 搜索，取最匹配
            try:
                rows = cfg["search"]("%s %s" % (item.get("title", ""),
                                                item.get("artist", "").split(" / ")[0]), 10)
            except Exception:
                rows = []
            nt, na = norm(item.get("title")), norm(item.get("artist").split(" / ")[0])
            best = None
            for r in rows:
                if norm(r["title"]) == nt and (not na or na[:2] in norm(r["artist"])):
                    best = r
                    break
            if best is None:
                for r in rows:
                    if norm(r["title"]) == nt:
                        best = r
                        break
            if best:
                try:
                    u = cfg["url"](best["id"])
                except Exception:
                    u = None
                if u:
                    res = {"ok": True, "url": u, "via": s, "via_name": cfg["name"],
                           "title": best["title"], "artist": best["artist"],
                           "falls": tried}
                    cache_put(URL_CACHE, key, res)
                    return res
            tried.append("%s:无匹配" % cfg["name"])

    res = {"ok": False, "error": "所有源均无可用直链", "falls": tried}
    cache_put(URL_CACHE, key, res)
    return res


def probe(items):
    """并发探测可播性"""
    def one(it):
        r = resolve_url(it)
        it = dict(it)
        it["playable"] = bool(r.get("ok"))
        it["via"] = r.get("via_name") if r.get("ok") else ""
        return it
    return list(POOL.map(one, items[:40]))


# ----------------------------------------------------------------- HTTP 服务
class Handler(BaseHTTPRequestHandler):
    server_version = "MusicHub/1.0"

    def log_message(self, fmt, *args):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path in ("/", "/index.html"):
            return self.serve_file("index.html", "text/html; charset=utf-8")
        if path == "/api/search":
            kw = (qs.get("kw") or [""])[0].strip()
            if not kw:
                return self._json({"error": "缺少关键词"}, 400)
            limit = int((qs.get("limit") or ["30"])[0])
            only = (qs.get("source") or [None])[0]
            try:
                return self._json(do_search(kw, limit, only))
            except Exception as e:
                return self._json({"error": str(e)[:200]}, 500)
        if path == "/api/tags":
            return self._json({"tags": [{"key": t["key"], "name": t["name"],
                                         "emoji": t["emoji"], "type": t["type"]}
                                        for t in TAGS]})
        if path == "/api/channel":
            key = (qs.get("key") or [""])[0]
            limit = int((qs.get("limit") or ["60"])[0])
            refresh = (qs.get("refresh") or ["0"])[0] in ("1", "true", "yes")
            try:
                if key == "__rec":
                    return self._json(do_recommend(limit, refresh))
                return self._json(do_channel(key, limit, refresh))
            except KeyError:
                return self._json({"error": "未知标签"}, 400)
            except Exception as e:
                return self._json({"error": str(e)[:200]}, 500)
        if path == "/api/recommend":
            limit = int((qs.get("limit") or ["40"])[0])
            refresh = (qs.get("refresh") or ["0"])[0] in ("1", "true", "yes")
            try:
                return self._json(do_recommend(limit, refresh))
            except Exception as e:
                return self._json({"error": str(e)[:200]}, 500)
        if path == "/api/record":
            try:
                item = json.loads((qs.get("item") or ["{}"])[0])
            except Exception:
                item = {}
            tag = (qs.get("tag") or [""])[0]
            if not item or not item.get("title"):
                return self._json({"ok": False, "error": "参数错误"}, 400)
            return self._json({"ok": True, "profile": record_play(item, tag)})
        if path == "/api/profile":
            return self._json(summarize_history())
        if path == "/api/url":
            try:
                item = json.loads((qs.get("item") or ["{}"])[0])
            except Exception:
                item = {}
            if not item:
                return self._json({"ok": False, "error": "参数错误"}, 400)
            r = resolve_url(item)
            if r.get("ok"):
                r["stream"] = "/stream?u=" + urllib.parse.quote(
                    base64.urlsafe_b64encode(r["url"].encode()).decode())
            return self._json(r)
        if path == "/api/probe":
            try:
                items = json.loads((qs.get("items") or ["[]"])[0])
            except Exception:
                items = []
            if not items:
                return self._json({"error": "参数错误"}, 400)
            return self._json({"items": probe(items)})
        if path == "/api/sources":
            return self._json({"sources": [
                {"key": k, "name": v["name"]} for k, v in SOURCES.items()]})
        if path == "/stream":
            b64 = (qs.get("u") or [""])[0]
            if not b64:
                return self._json({"error": "缺少地址"}, 400)
            try:
                target = base64.urlsafe_b64decode(b64.encode()).decode()
            except Exception:
                return self._json({"error": "地址解析失败"}, 400)
            return self.proxy_stream(target)
        return self._json({"error": "not found"}, 404)

    def serve_file(self, name, ctype):
        fp = os.path.join(ROOT, name)
        if not os.path.exists(fp):
            return self._json({"error": "文件缺失：" + name}, 404)
        data = open(fp, "rb").read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def proxy_stream(self, target):
        host = urllib.parse.urlparse(target).netloc
        ref = "https://www.kuwo.cn/" if "kuwo" in host else "https://music.163.com/"
        h = {"User-Agent": UA, "Referer": ref, "Accept": "*/*"}
        rng = self.headers.get("Range")
        if rng:
            h["Range"] = rng
        try:
            req = urllib.request.Request(target, headers=h)
            resp = urllib.request.urlopen(req, timeout=20)
        except urllib.error.HTTPError as e:
            if e.code == 403:
                # 部分节点需要换 https / 去掉 referer 重试一次
                try:
                    resp = urllib.request.urlopen(
                        urllib.request.Request(target, headers={"User-Agent": UA}),
                        timeout=20)
                except Exception:
                    return self._json({"error": "资源拒绝访问(403)"}, 502)
            else:
                return self._json({"error": "上游错误 %s" % e.code}, 502)
        except Exception as e:
            return self._json({"error": "拉流失败: %s" % str(e)[:80]}, 502)
        self.send_response(resp.status if resp.status in (200, 206) else 200)
        ctype = resp.headers.get("Content-Type") or "audio/mpeg"
        self.send_header("Content-Type", ctype)
        for k in ("Content-Length", "Content-Range", "Accept-Ranges"):
            v = resp.headers.get(k)
            if v:
                self.send_header(k, v)
        self.send_header("Accept-Ranges", resp.headers.get("Accept-Ranges") or "bytes")
        self.end_headers()
        try:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)
        except Exception:
            pass
        finally:
            try:
                resp.close()
            except Exception:
                pass


def pick_port():
    for p in range(BASE_PORT, BASE_PORT + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex((HOST, p)) != 0:
                return p
    return BASE_PORT


def main():
    port = pick_port()
    srv = ThreadingHTTPServer((HOST, port), Handler)
    url = "http://%s:%d/" % (HOST, port)
    print("=" * 56)
    print("  在线音乐聚合播放器已启动")
    print("  地址：%s" % url)
    print("  源：%s" % "、".join(v["name"] for v in SOURCES.values()))
    print("  关闭此窗口即停止服务")
    print("=" * 56)
    try:
        import webbrowser
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    except Exception:
        pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已退出")


if __name__ == "__main__":
    main()
