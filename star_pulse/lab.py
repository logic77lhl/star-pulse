"""数据实验室（lab.html）：只用已有快照库，再切六个角度看一遍。

六个榜单：
  1. 连续上涨榜    —— 截至最新一天，连续多少天星数都在涨
  2. 异常暴增榜    —— 今日涨幅相对自身近 30 天波动的 z-score
  3. 峰值回撤榜    —— 相对历史最高星数跌了多少
  4. 类别增长榜    —— 按 analyze.classify 的分类汇总今日新增
  5. 历史单日纪录  —— 所有相邻快照日里最大的单日新增
  6. 今日新面孔    —— 第一次出现在快照里的仓库

原则与主看板一致：零第三方依赖、纯标准库、服务端渲染（零 JS）、只信快照相减。
"""

from __future__ import annotations

import math
import sqlite3

from . import analyze, theme
from .config import Settings
from .theme import esc, fmt_int, kpi, repo_link, table

_ACTIVE = "r.is_fork = 0 AND r.is_archived = 0"


def _clean_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        f"""SELECT s.repo_id, s.snap_date, s.stars,
                   r.full_name, r.language, r.description, r.topics,
                   r.repo_created, r.first_seen
            FROM snapshot s JOIN repo r ON r.repo_id = s.repo_id
            WHERE {_ACTIVE}
            ORDER BY s.repo_id, s.snap_date"""
    ).fetchall()


def _load(conn: sqlite3.Connection) -> tuple[dict[int, dict[str, int]], dict[int, dict]]:
    series: dict[int, dict[str, int]] = {}
    meta: dict[int, dict] = {}
    for r in _clean_rows(conn):
        rid = r["repo_id"]
        series.setdefault(rid, {})[r["snap_date"]] = int(r["stars"])
        if rid not in meta:
            meta[rid] = {
                "repo_id": rid,
                "full_name": r["full_name"],
                "language": r["language"] or "",
                "description": r["description"] or "",
                "topics": r["topics"] or "",
                "repo_created": r["repo_created"] or "",
                "first_seen": r["first_seen"] or "",
            }
    return series, meta


def compute_lab(conn: sqlite3.Connection, dates: list[str], summary: list[dict] | None = None) -> dict:
    """计算六个榜单。只读快照库，不写任何文件。"""
    if len(dates) < 2:
        return {"empty": True, "dates": len(dates)}
    latest, prev = dates[-1], dates[-2]
    series, meta = _load(conn)

    # 1) 连续上涨榜：从 latest 往前逐日检查相邻两天都严格上涨
    streak_rows: list[dict] = []
    for rid, s in series.items():
        if latest not in s:
            continue
        i = len(dates) - 1
        streak = 0
        while (
            i > 0
            and dates[i] in s
            and dates[i - 1] in s
            and s[dates[i]] > s[dates[i - 1]]
        ):
            streak += 1
            i -= 1
        if streak >= 1:
            base = dates[i]
            gain = s[latest] - s[base] if base in s else 0
            streak_rows.append({
                **meta[rid],
                "streak": streak,
                "delta": gain,
                "stars": s[latest],
            })
    streak_rows.sort(key=lambda r: (-r["streak"], -r["delta"], r["full_name"]))
    streak_top = streak_rows[:10]

    # 2) 异常暴增榜：最近 30 个相邻日 delta 的 z-score（至少 8 个点才计算）
    z_rows: list[dict] = []
    for rid, s in series.items():
        if latest not in s or prev not in s:
            continue
        ds: list[int] = []
        i = len(dates) - 1
        while i > 0 and len(ds) < 30 and dates[i] in s and dates[i - 1] in s:
            ds.append(s[dates[i]] - s[dates[i - 1]])
            i -= 1
        ds.reverse()
        if len(ds) < 8:
            continue
        today = ds[-1]
        # 只要「今日至少 +20 星」的，否则榜首会被 +2 星的冷门仓库占掉
        if today < 20:
            continue
        hist = ds[:-1]
        mean = sum(hist) / len(hist)
        var = sum((x - mean) ** 2 for x in hist) / len(hist)
        std = math.sqrt(var)
        z = (today - mean) / std if std > 0 else (99.0 if today > 0 else 0.0)
        z_rows.append({
            **meta[rid],
            "delta": today,
            "z": z,
            "mean": mean,
            "std": std,
            "stars": s[latest],
        })
    z_rows.sort(key=lambda r: (-r["z"], -r["delta"], r["full_name"]))
    z_top = z_rows[:10]

    # 3) 峰值回撤榜：当前星数相对历史最高点的回撤
    draw_rows: list[dict] = []
    for rid, s in series.items():
        if latest not in s:
            continue
        cur = s[latest]
        peak = max(s.values())
        if peak > cur:
            drop = peak - cur
            draw_rows.append({
                **meta[rid],
                "stars": cur,
                "peak": peak,
                "drop": drop,
                "pct": drop / peak * 100 if peak else 0.0,
            })
    draw_rows.sort(key=lambda r: (-r["drop"], -r["pct"], r["full_name"]))
    draw_top = draw_rows[:10]

    # 4) 类别增长榜：复用主看板的分类器
    projects = analyze.project_rows(conn, latest, prev)
    cats: dict[str, dict] = {}
    for r in projects:
        c = analyze.classify(r)
        e = cats.setdefault(c, {"name": c, "gain": 0, "gainers": 0, "total": 0})
        e["total"] += 1
        d = int(r.get("delta") or 0)
        if d > 0:
            e["gain"] += d
            e["gainers"] += 1
    cat_rows = sorted(cats.values(), key=lambda c: (-c["gain"], -c["gainers"]))
    cat_rows = [c for c in cat_rows if c["gain"] > 0][:10]

    # 5) 历史单日纪录：遍历所有相邻快照日，每个窗口取前 3
    record_rows: list[dict] = []
    for i in range(1, len(dates)):
        day, pday = dates[i], dates[i - 1]
        rows = conn.execute(
            f"""SELECT r.full_name, r.language,
                       s1.stars - s0.stars AS delta, s1.stars AS stars
                FROM snapshot s1
                JOIN snapshot s0 ON s0.repo_id = s1.repo_id AND s0.snap_date = :p
                JOIN repo r ON r.repo_id = s1.repo_id
                WHERE s1.snap_date = :d AND {_ACTIVE} AND s1.stars > s0.stars
                ORDER BY delta DESC LIMIT 3""",
            {"d": day, "p": pday},
        ).fetchall()
        for r in rows:
            record_rows.append({
                "full_name": r["full_name"],
                "language": r["language"] or "",
                "delta": int(r["delta"]),
                "stars": int(r["stars"]),
                "date": day,
            })
    record_rows.sort(key=lambda r: (-r["delta"], r["date"]))
    record_top = record_rows[:10]

    # 6) 今日新面孔：第一次出现在快照里的仓库（最早快照日 = latest）
    new_rows = conn.execute(
        f"""SELECT r.repo_id, r.full_name, r.language, r.description, r.topics, s.stars
            FROM snapshot s JOIN repo r ON r.repo_id = s.repo_id
            WHERE s.snap_date = :latest AND {_ACTIVE}
              AND NOT EXISTS (SELECT 1 FROM snapshot s0
                              WHERE s0.repo_id = s.repo_id AND s0.snap_date < :latest)
            ORDER BY s.stars DESC, r.full_name LIMIT 10""",
        {"latest": latest},
    ).fetchall()
    new_total = conn.execute(
        f"""SELECT COUNT(*) c FROM snapshot s JOIN repo r ON r.repo_id = s.repo_id
            WHERE s.snap_date = :latest AND {_ACTIVE}
              AND NOT EXISTS (SELECT 1 FROM snapshot s0
                              WHERE s0.repo_id = s.repo_id AND s0.snap_date < :latest)""",
        {"latest": latest},
    ).fetchone()["c"]

    return {
        "empty": False,
        "latest": latest,
        "prev": prev,
        "days": len(dates),
        "streak": streak_top,
        "max_streak": streak_top[0]["streak"] if streak_top else 0,
        "zscore": z_top,
        "drawdown": draw_top,
        "categories": cat_rows,
        "records": record_top,
        "max_record": record_top[0] if record_top else None,
        "new_faces": [dict(r) for r in new_rows],
        "new_total": int(new_total),
    }


# ── 渲染 ────────────────────────────────────────────────────────
def _cat_bars(cats: list[dict]) -> str:
    if not cats:
        return '<p class="muted">今天没有上涨的类别。</p>'
    peak = max(c["gain"] for c in cats) or 1
    out = []
    for i, c in enumerate(cats, 1):
        width = max(1.5, c["gain"] / peak * 100)
        top = " top" if i <= 3 else ""
        out.append(
            f'<div class="lb-row{top}" title="{esc(c["name"])}　+{c["gain"]:,}">'
            f'<span class="lb-rank">{i}</span>'
            f'<span class="lb-name">{esc(c["name"])}'
            f'<span class="sub"><span>{c["gainers"]} 个上涨 / {c["total"]} 个</span></span></span>'
            f'<span class="lb-track"><i style="width:{width:.2f}%"></i></span>'
            f'<span class="lb-val">+{c["gain"]:,}</span></div>'
        )
    return '<div class="leaderboard">' + "".join(out) + "</div>"


def _z_fmt(z: float) -> str:
    return "∞" if z >= 90 else f"{z:.1f}"


def _table(headers: list[str], rows: list[list]) -> str:
    return table(headers, rows, scroll=True)


def build_lab(
    settings: Settings,
    conn: sqlite3.Connection,
    dates: list[str] | None = None,
    summary: list[dict] | None = None,
) -> dict:
    """生成 docs/lab.html。返回摘要。失败由调用方兜底，不应拖垮主看板。"""
    from .site import _panel, _section_cap, _topbar  # 延迟导入：避免 site <-> lab 循环

    docs = settings.root / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    dates = dates or analyze.all_snapshot_dates(conn)
    latest = dates[-1] if dates else "—"
    first = dates[0] if dates else "—"
    data = compute_lab(conn, dates, summary)

    sitenav = theme.sitenav("lab")
    if data.get("empty"):
        body = sitenav + _topbar(
            "数据实验室<br><span class=\"brand\">还需要至少两天的快照。</span>",
            "数据实验室基于每日快照的相邻日相减；目前快照天数不足。",
            [f'<span class="pill">◷ 数据截至 <b>{esc(str(latest))}</b></span>',
             f'<span class="pill">◈ 已积累 <b>{len(dates)}</b> 天</span>'],
            eyebrow=f"STAR-PULSE LAB · {first} — {latest} · {len(dates)} DAYS",
        ) + _panel("预热中", '<p class="muted">至少需要两天快照才能计算连续上涨、z-score 与历史纪录。</p>')
        (docs / "lab.html").write_text(
            theme.page(f"star-pulse · 数据实验室（{latest}）", body), encoding="utf-8"
        )
        return {"lab": str(docs / "lab.html"), "empty": True}

    anchors = (
        '<nav class="anchors">'
        '<a href="#streak">连续上涨</a><a href="#zscore">异常暴增</a>'
        '<a href="#drawdown">峰值回撤</a><a href="#category">类别增长</a>'
        '<a href="#records">历史纪录</a><a href="#newfaces">今日新面孔</a>'
        "</nav>"
    )
    nav = sitenav + anchors

    # 指标条
    max_rec = data["max_record"]
    top_cat = data["categories"][0] if data["categories"] else None
    kpis = (
        kpi("最长连涨", fmt_int(data["max_streak"]), "天",
            detail=(data["streak"][0]["full_name"] if data["streak"] else ""), primary=True)
        + kpi("单日纪录", (f"+{max_rec['delta']:,}" if max_rec else "—"),
              detail=(f"{max_rec['full_name']} · {max_rec['date']}" if max_rec else ""))
        + kpi("今日新面孔", fmt_int(data["new_total"]), "个", detail=f"首次出现在 {latest} 快照")
        + kpi("今日最热类别", (esc(top_cat["name"]) if top_cat else "—"),
              detail=(f"+{top_cat['gain']:,} 星 · {top_cat['gainers']} 个上涨" if top_cat else ""))
    )

    # 表 1：连续上涨
    streak_tbl = _table(
        ["#", "项目", "连涨", "区间涨幅", "当前 ★", "语言"],
        [
            [str(i), repo_link(r["full_name"]), f'{r["streak"]} 天',
             f'+{r["delta"]:,}', f'{r["stars"]:,}', esc(r["language"] or "—")]
            for i, r in enumerate(data["streak"], 1)
        ],
    ) if data["streak"] else '<p class="muted">今天没有连涨项目。</p>'

    # 表 2：异常暴增
    z_tbl = _table(
        ["#", "项目", "今日 +", "z-score", "前 29 日均值", "标准差", "语言"],
        [
            [str(i), repo_link(r["full_name"]), f'+{r["delta"]:,}',
             _z_fmt(r["z"]), f'{r["mean"]:,.1f}', f'{r["std"]:,.1f}',
             esc(r["language"] or "—")]
            for i, r in enumerate(data["zscore"], 1)
        ],
    ) if data["zscore"] else '<p class="muted">今天没有足够历史点的暴增项目。</p>'

    # 表 3：峰值回撤
    draw_tbl = _table(
        ["#", "项目", "当前 ★", "历史峰值 ★", "回撤", "回撤 %", "语言"],
        [
            [str(i), repo_link(r["full_name"]), f'{r["stars"]:,}', f'{r["peak"]:,}',
             f'-{r["drop"]:,}', f'-{r["pct"]:.1f}%', esc(r["language"] or "—")]
            for i, r in enumerate(data["drawdown"], 1)
        ],
    ) if data["drawdown"] else '<p class="muted">没有从峰值回撤的项目。</p>'

    # 表 4：历史单日纪录
    rec_tbl = _table(
        ["#", "日期", "项目", "单日新增", "当日 ★", "语言"],
        [
            [str(i), esc(r["date"]), repo_link(r["full_name"]), f'+{r["delta"]:,}',
             f'{r["stars"]:,}', esc(r["language"] or "—")]
            for i, r in enumerate(data["records"], 1)
        ],
    ) if data["records"] else '<p class="muted">还没有相邻两天的快照。</p>'

    # 表 5：今日新面孔
    def _desc(s: str, n: int = 50) -> str:
        s = (s or "").strip().replace("\n", " ")
        return esc(s if len(s) <= n else s[: n - 1] + "…")

    new_tbl = _table(
        ["#", "项目", "当前 ★", "语言", "简介"],
        [
            [str(i), repo_link(r["full_name"]), f'{int(r["stars"]):,}',
             esc(r["language"] or "—"), _desc(r["description"])]
            for i, r in enumerate(data["new_faces"], 1)
        ],
    ) if data["new_faces"] else '<p class="muted">今天没有首次入库的项目。</p>'

    aside = (
        "<p>看板回答「今天怎么样」；实验室回答「谁在持续涨、谁在退潮、哪个类别最热」。</p>"
        "<p>不引入任何新数据源 —— 全部由同一份每日快照库现场计算，仍是零第三方依赖。</p>"
        '<p class="q">同一张照片，可以换很多种剪法。</p>'
    )

    body = (
        nav
        + _topbar(
            f'数据实验室<br><span class="brand">{len(dates)} 天快照里的 6 个榜单。</span>',
            "把「两张照片相减」再切六个角度：连续上涨、异常暴增、峰值回撤、类别增长、"
            "历史单日纪录、今日新面孔。纯标准库服务端渲染，不依赖任何外部脚本。",
            [f'<span class="pill">◷ 数据截至 <b>{esc(latest)}</b></span>',
             f'<span class="pill">◈ 已积累 <b>{len(dates)}</b> 天</span>',
             f'<span class="pill">◉ 连续上涨 <b>{len(data["streak"])}</b> 个</span>',
             f'<span class="pill">◍ 今日新面孔 <b>{data["new_total"]}</b> 个</span>'],
            eyebrow=f"STAR-PULSE LAB · {first} — {latest} · {len(dates)} DAYS",
            aside=aside,
        )
        + f'<div class="kpis">{kpis}</div>'
        + _section_cap("01", "谁在持续涨", f"窗口截至 {latest}")
        + '<div class="grid-2" id="streak">'
        + _panel(
            "连续上涨榜 · Top 10",
            streak_tbl,
            note="从最新一天往前逐日检查：相邻两天都严格上涨才算连涨；遇到缺失日或下跌即中断。区间涨幅 = 连涨区间首日到最新一天。",
        )
        + _panel(
            "异常暴增榜 · Top 10",
            z_tbl,
            note="今日涨幅相对自身最近 30 个相邻日涨幅的 z-score（至少 8 个历史点）。标准差为 0 且今日上涨显示 ∞；分数越高越偏离常态。",
        )
        + "</div>"
        + _section_cap("02", "谁在退潮 / 哪个类别热")
        + '<div class="grid-2" id="drawdown">'
        + _panel(
            "峰值回撤榜 · Top 10",
            draw_tbl,
            note="当前星数相对历史最高星数的回撤。「回撤」= 峰值 − 当前；「回撤 %」= 回撤 / 峰值。仅统计最新快照仍在池中的项目。",
        )
        + '<div id="category">'
        + _panel(
            "类别增长榜 · Top 10",
            _cat_bars(data["categories"]),
            note=f"今日（{data['prev']} → {latest}）各分类的正向新增星数合计；分类复用主看板 analyze.classify 的关键词规则。",
        )
        + "</div></div>"
        + _section_cap("03", "历史纪录与今日新面孔")
        + '<div class="grid-2" id="records">'
        + _panel(
            "历史单日纪录 · Top 10",
            rec_tbl,
            note="遍历所有相邻快照日（每个窗口取当日前 3 再汇总）得到的最大单日新增 Top 10。",
        )
        + '<div id="newfaces">'
        + _panel(
            "今日新面孔 · Top 10",
            new_tbl,
            note=f"{latest} 第一次出现在追踪池里的项目（{data['new_total']} 个），按当前星数排序。",
            more='<a class="more" href="projects.html">查看全部项目 →</a>',
        )
        + "</div></div>"
        + '<footer><a href="index.html">返回看板</a> · <a href="projects.html">项目名单</a> · '
          '<a href="codex.html">卡库图鉴</a> · 由 '
          '<a href="https://github.com/logic77lhl/star-pulse">star-pulse</a> 自动生成。'
          "所有数值来自每日快照相减与现场统计，未经任何模型改写。</footer>"
    )

    out = docs / "lab.html"
    out.write_text(theme.page(f"star-pulse · 数据实验室（{latest}）", body), encoding="utf-8")
    return {
        "lab": str(out),
        "streak_top": data["streak"][0]["full_name"] if data["streak"] else None,
        "new_faces": data["new_total"],
    }
