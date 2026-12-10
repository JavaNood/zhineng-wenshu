"""按开发方案生成 2026 年上半年的企业日表和用户日表。"""
from __future__ import annotations

import csv
import json
import random
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "Tianshu_Flywheel"
START = date(2026, 1, 1)
END = date(2026, 6, 30)
YIDONG = "5d3fdc22dbdd7a668be5fbff"
LIANGZI = "649be446ca68ce13b609e27d"
SHENXIN = "65e6d31a7b69e028b2d62d1d"
WEEK_ZERO = (date(2026, 6, 23), date(2026, 6, 29))
FORBIDDEN = ("中移", "移动", "铁通", "宽带")

INDUSTRIES = {
    "制造业": ("通用设备制造", "汽车制造"),
    "批发和零售业": ("批发业", "零售业"),
    "建筑业": ("房屋建筑", "土木工程"),
    "信息传输软件和信息技术服务业": ("软件开发", "互联网服务"),
    "租赁和商务服务业": ("商务服务业", "租赁业"),
    "教育": ("学历教育", "职业培训"),
    "卫生和社会工作": ("医院", "社会工作"),
    "公共管理": ("公共管理", "社会保障"),
}
CITIES = {
    "广东": ("广州", "深圳", "佛山"),
    "浙江": ("杭州", "宁波", "温州"),
    "江苏": ("南京", "苏州", "无锡"),
    "山东": ("青岛", "济南", "烟台"),
    "四川": ("成都", "绵阳", "德阳"),
    "湖北": ("武汉", "宜昌", "襄阳"),
}
BRANDS = (
    "华信", "鼎盛", "远航", "博瑞", "嘉和", "明德", "正泰", "恒通", "安达", "科源",
    "盛达", "宏图", "启明", "瑞丰", "德信", "万邦", "新源", "天成", "海纳", "立业",
    "嘉诚", "永泰", "和信", "卓远", "金桥", "南翔", "北辰", "东临", "西城", "中联",
)
TRADE = ("科技", "实业", "商贸", "工程", "信息", "服务", "发展", "集团")
APPS = ("日程", "审批", "网盘", "公告", "考勤", "邮箱", "会议", "报表")
ENT_FIELDS = [
    "dt", "enterprise_id", "enterprise_name", "enterprise_status", "enterprise_province",
    "enterprise_city", "primary_industry", "secondary_industry", "enterprise_name_category",
    "is_certified_enterprise", "create_time", "enterprise_user_count", "enterprise_active_group",
    "enterprise_channel_id", "daily_login_user_count", "daily_login_cnt", "c2c_msg_cnt",
    "group_msg_cnt", "ai_official_comm_user_cnt", "ai_official_call_cnt", "contact_chg_cnt",
    "purchase_dtl", "hist_purchase_dtl", "quick_notice_msg_cnt", "ct_total_reach_cnt",
    "group_invt_cnt", "friend_req_cnt", "login_dev_cnt", "is_blacklist",
]
USER_FIELDS = [
    "dt", "user_id", "operator", "user_enterprise_attribute", "is_user_real_name_authenticated",
    "is_v_network_user", "app_identifier_used", "terminal_version", "hardware_device_model",
    "enterprise_id", "province", "city", "daily_successful_login_count_any_client",
    "user_active_group", "msg_send_cnt", "msg_single_send_cnt", "call_total_cnt",
    "contact_func_total_use_cnt", "contact_func_search_cnt", "contact_func_add_emp_cnt",
    "contact_func_del_emp_cnt", "workbench_app_click_cnt", "workbench_click_details",
    "search_func_use_cnt", "quick_notify_send_total_cnt", "up_req_to_robot_cnt",
    "sku_buy_cnt", "sku_buy_detail", "daily_unique_login_devices",
    "is_overseas_ip_included_in_login", "is_new_device_used_in_login_within_half_year",
    "is_abnormal_login_time_behavior_present", "frd_add_req_cnt", "grp_new_cnt",
]


def _days():
    cur = START
    while cur <= END:
        yield cur
        cur += timedelta(days=1)


def _name(rng: random.Random, province: str, category: str, seq: int) -> str:
    city = rng.choice(CITIES[province])
    if category == "4":
        return f"{city}{rng.choice(BRANDS)}测试科技有限公司"
    if category == "5":
        return f"{rng.choice(BRANDS)} {city} Technology Co Ltd"
    if category == "6":
        return f"{860120 + seq:06d}"
    base = f"{city}{rng.choice(BRANDS)}{rng.choice(TRADE)}有限公司"
    if category == "3":
        token = rng.choice(("中移", "移动", "铁通", "宽带"))
        return f"{city}{token}{rng.choice(BRANDS)}{rng.choice(TRADE)}有限公司"
    return base


def _group(ent: dict, day: date) -> str:
    if ent["enterprise_status"] not in ("存续", "在业"):
        return "chronicallyLost"
    age = (day - ent["created"]).days
    if ent["enterprise_channel_id"] == "15" and 0 <= age < 7:
        return "new"
    if ent["enterprise_channel_id"] == "15" and age < 14:
        return "inactive"
    if ent["keep_active"]:
        return "active"
    if ent["primary_industry"] in ("建筑业", "批发和零售业") and day >= date(2026, 4, 1):
        return "temporarilyLost"
    bucket = (ent["idx"] + day.toordinal()) % 10
    if bucket < 5:
        return "active"
    if bucket < 7:
        return "inactive"
    if bucket < 9:
        return "temporarilyLost"
    return "chronicallyLost"


def _build_enterprises(rng: random.Random) -> list[dict]:
    provinces = list(CITIES)
    industries = list(INDUSTRIES)
    rows = []
    for i in range(900):
        if i < 18:
            province = "广东" if i < 10 else "浙江"
            industry = "信息传输软件和信息技术服务业" if i % 2 == 0 else "制造业"
            user_count = 12000 + i * 800
            created = date(2025, 8, 1) + timedelta(days=i)
            channel = "0"
            category = "7"
            status = "存续"
        elif i == 18:
            province, industry, user_count = "广东", "信息传输软件和信息技术服务业", 8600
            created, channel, category, status = date(2025, 9, 18), "1", "3", "存续"
        elif 100 <= i < 180:
            province = provinces[i % len(provinces)]
            industry = industries[i % len(industries)]
            user_count = 30 + (i % 50)
            created = date(2026, 4, 1) + timedelta(days=(i - 100) % 70)
            channel, category, status = "15", "7", "在业"
        else:
            province = provinces[i % len(provinces)]
            industry = industries[(i // 3) % len(industries)]
            user_count = 40 + (i * 17) % 760
            created = date(2025, 7, 1) + timedelta(days=(i * 3) % 520)
            if created > END:
                created = date(2026, 3, 1)
            channel = ("0", "1", "16")[i % 3]
            status = "注销" if i % 47 == 0 and i > 18 else "存续"
            if i % 29 == 0:
                category = "1"
            elif i % 29 == 1:
                category = "2"
            elif i % 29 == 2:
                category = "3"
            elif i % 29 == 3:
                category = "4"
            elif i % 29 == 4:
                category = "5"
            elif i % 29 == 5:
                category = "6"
            else:
                category = "7"
        if category in ("1", "2"):
            province = provinces[i % len(provinces)]
        name = "中移互联网有限公司" if i == 18 else _name(rng, province, category, i)
        if category in ("1", "2"):
            for token in FORBIDDEN:
                name = name.replace(token, "华")
        secondary = INDUSTRIES[industry][i % 2]
        keep_active = (
            category != "4"
            and status in ("存续", "在业")
            and province in ("广东", "浙江")
            and industry == "信息传输软件和信息技术服务业"
        ) or i < 19
        rows.append({
            "idx": i,
            "enterprise_id": f"E{i + 1:04d}",
            "enterprise_name": name,
            "enterprise_status": status,
            "enterprise_province": province,
            "enterprise_city": CITIES[province][i % len(CITIES[province])],
            "primary_industry": industry,
            "secondary_industry": secondary,
            "enterprise_name_category": category,
            "is_certified_enterprise": "0" if i % 11 == 0 else "1",
            "created": created,
            "create_time": datetime(created.year, created.month, created.day, 10, 0, 0).strftime("%Y-%m-%d %H:%M:%S"),
            "enterprise_user_count": user_count,
            "enterprise_channel_id": channel,
            "is_blacklist": "1" if i % 53 == 0 else "0",
            "keep_active": keep_active or i < 19,
        })
    return rows


def _purchase(ent: dict, day: date, hist: dict) -> tuple[str, str]:
    bought = {}
    if ent["idx"] % 17 == day.day % 17 and _group(ent, day) == "active":
        sku = "AI通信助手" if ent["idx"] % 2 == 0 else "基础版坐席"
        bought[sku] = 1 + ent["idx"] % 3
        hist[sku] = hist.get(sku, 0) + bought[sku]
    return json.dumps(bought, ensure_ascii=False), json.dumps(dict(hist), ensure_ascii=False)


def _write_enterprises(ents: list[dict]) -> None:
    path = OUT / "fact_企业日.csv"
    hist = {ent["enterprise_id"]: {} for ent in ents}
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=ENT_FIELDS)
        writer.writeheader()
        for day in _days():
            for ent in ents:
                if day < ent["created"]:
                    continue
                group = _group(ent, day)
                alive = group in ("active", "new")
                login_users = (2 + ent["enterprise_user_count"] // 80) if alive else 0
                if ent["enterprise_channel_id"] == "15" and (day - ent["created"]).days < 14:
                    login_users = 0
                    group = "new" if (day - ent["created"]).days < 7 else "inactive"
                busy = alive and ent["enterprise_province"] in ("广东", "浙江") and "信息传输" in ent["primary_industry"]
                ai_zero = (
                    ent["enterprise_province"] == "浙江"
                    and ent["enterprise_user_count"] > 100
                    and WEEK_ZERO[0] <= day <= WEEK_ZERO[1]
                )
                ai_users = 0 if (ai_zero or not alive) else (1 + ent["idx"] % 4)
                daily, cumulative = _purchase(ent, day, hist[ent["enterprise_id"]])
                quick = (8 + ent["idx"] % 10) if alive else 0
                writer.writerow({
                    "dt": day.strftime("%Y%m%d"),
                    "enterprise_id": ent["enterprise_id"],
                    "enterprise_name": ent["enterprise_name"],
                    "enterprise_status": ent["enterprise_status"],
                    "enterprise_province": ent["enterprise_province"],
                    "enterprise_city": ent["enterprise_city"],
                    "primary_industry": ent["primary_industry"],
                    "secondary_industry": ent["secondary_industry"],
                    "enterprise_name_category": ent["enterprise_name_category"],
                    "is_certified_enterprise": ent["is_certified_enterprise"],
                    "create_time": ent["create_time"],
                    "enterprise_user_count": ent["enterprise_user_count"],
                    "enterprise_active_group": group,
                    "enterprise_channel_id": ent["enterprise_channel_id"],
                    "daily_login_user_count": login_users,
                    "daily_login_cnt": login_users * 2,
                    "c2c_msg_cnt": (40 if busy else 6) if alive else 0,
                    "group_msg_cnt": (90 if busy else 8) if alive else 0,
                    "ai_official_comm_user_cnt": ai_users,
                    "ai_official_call_cnt": ai_users * 2,
                    "contact_chg_cnt": 2 if alive else 0,
                    "purchase_dtl": daily,
                    "hist_purchase_dtl": cumulative,
                    "quick_notice_msg_cnt": quick,
                    "ct_total_reach_cnt": max(quick and 3, ai_users),
                    "group_invt_cnt": 1 if alive else 0,
                    "friend_req_cnt": 2 if alive else 0,
                    "login_dev_cnt": min(6, login_users) if login_users else 0,
                    "is_blacklist": ent["is_blacklist"],
                })


def _build_users(rng: random.Random, ents: list[dict]) -> list[dict]:
    users = []
    seq = 1
    for ent in ents:
        quota = 12 if ent["idx"] < 19 else 7
        for _ in range(quota):
            attribute = "1" if ent["enterprise_name_category"] in ("1", "2", "3") and seq % 3 else "2"
            users.append(_user(seq, ent, attribute, rng))
            seq += 1
    for _ in range(300):
        users.append(_user(seq, None, "3", rng))
        seq += 1
    paired = [u for u in users if u["home"]][:600]
    for n, user in enumerate(paired):
        other = ents[(user["home"]["idx"] + 17) % len(ents)]
        if other["enterprise_id"] != user["home"]["enterprise_id"]:
            user["enterprise_id"] = user["home"]["enterprise_id"] + "," + other["enterprise_id"]
    return users


def _user(seq: int, ent: dict | None, attribute: str, rng: random.Random) -> dict:
    apps = (YIDONG, YIDONG, YIDONG, LIANGZI, SHENXIN)
    created = ent["created"] if ent else date(2025, 11, 1)
    return {
        "user_id": f"U{seq:05d}",
        "operator": ("移动", "联通", "电信")[seq % 3],
        "user_enterprise_attribute": attribute,
        "is_user_real_name_authenticated": "0" if seq % 9 == 0 else "1",
        "is_v_network_user": "1" if seq % 5 == 0 else "0",
        "app_identifier_used": apps[seq % 5],
        "terminal_version": "HBG/3.5.7" if seq % 2 == 0 else "微信小程序v1.0",
        "hardware_device_model": ("iPhone 13", "HUAWEI Mate 60", "Xiaomi 14")[seq % 3],
        "enterprise_id": "" if ent is None else ent["enterprise_id"],
        "province": "广东" if ent is None else ent["enterprise_province"],
        "city": "广州" if ent is None else ent["enterprise_city"],
        "created": created,
        "home": ent,
        "drop_q2": seq % 3 == 0,
    }


def _write_users(users: list[dict]) -> None:
    path = OUT / "fact_用户日.csv"
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=USER_FIELDS)
        writer.writeheader()
        for day in _days():
            weekday = day.weekday()
            for user in users:
                if day < user["created"]:
                    continue
                dropped = user["drop_q2"] and day >= date(2026, 4, 1)
                fresh_channel = (
                    user["home"] is not None
                    and user["home"]["enterprise_channel_id"] == "15"
                    and (day - user["created"]).days < 14
                )
                logging = (not dropped) and (not fresh_channel) and weekday in (0, 2, 4)
                login = "2" if logging else "0"
                if dropped and day >= date(2026, 4, 1):
                    group = "4"
                elif logging:
                    group = "2"
                elif (day - user["created"]).days < 7:
                    group = "1"
                else:
                    group = "3"
                msg = "0" if not logging else ("12" if day < date(2026, 4, 1) or not user["drop_q2"] else "0")
                contact = "0" if not logging else "3"
                workbench = "0" if not logging else "5"
                details = "" if workbench == "0" else f"{APPS[0]}=3;{APPS[1]}=2"
                writer.writerow({
                    "dt": day.isoformat(),
                    "user_id": user["user_id"],
                    "operator": user["operator"],
                    "user_enterprise_attribute": user["user_enterprise_attribute"],
                    "is_user_real_name_authenticated": user["is_user_real_name_authenticated"],
                    "is_v_network_user": user["is_v_network_user"],
                    "app_identifier_used": user["app_identifier_used"],
                    "terminal_version": user["terminal_version"],
                    "hardware_device_model": user["hardware_device_model"],
                    "enterprise_id": user["enterprise_id"],
                    "province": user["province"],
                    "city": user["city"],
                    "daily_successful_login_count_any_client": login,
                    "user_active_group": group,
                    "msg_send_cnt": msg,
                    "msg_single_send_cnt": "0" if msg == "0" else "4",
                    "call_total_cnt": "1" if logging else "0",
                    "contact_func_total_use_cnt": contact,
                    "contact_func_search_cnt": "1" if logging else "0",
                    "contact_func_add_emp_cnt": "1" if logging and weekday == 0 else "0",
                    "contact_func_del_emp_cnt": "0",
                    "workbench_app_click_cnt": workbench,
                    "workbench_click_details": details,
                    "search_func_use_cnt": "1" if logging else "0",
                    "quick_notify_send_total_cnt": "2" if logging else "0",
                    "up_req_to_robot_cnt": "1" if logging else "0",
                    "sku_buy_cnt": "1" if logging and weekday == 0 and day.day == 2 else "0",
                    "sku_buy_detail": "AI通信助手=1" if logging and weekday == 0 and day.day == 2 else "",
                    "daily_unique_login_devices": "1" if logging else "0",
                    "is_overseas_ip_included_in_login": "1" if logging and user["user_id"].endswith("0007") else "0",
                    "is_new_device_used_in_login_within_half_year": "0",
                    "is_abnormal_login_time_behavior_present": "0",
                    "frd_add_req_cnt": "1" if logging and weekday == 2 else "0",
                    "grp_new_cnt": "1" if logging and weekday == 4 else "0",
                })


def _check() -> None:
    import duckdb
    con = duckdb.connect()
    ent = str(OUT / "fact_企业日.csv")
    user = str(OUT / "fact_用户日.csv")
    ge, lt = con.execute(
        """
        SELECT
          COUNT(DISTINCT CASE WHEN enterprise_user_count >= 10000 THEN enterprise_id END),
          COUNT(DISTINCT CASE WHEN enterprise_user_count < 10000 THEN enterprise_id END)
        FROM read_csv_auto(?, header=true, types={'dt': 'VARCHAR'})
        WHERE dt = '20260630'
        """,
        [ent],
    ).fetchone()
    if (ge, lt) != (18, 882):
        raise SystemExit(f"成员数分段不是 18 和 882：{ge}, {lt}")
    q1, q2 = con.execute(
        """
        SELECT
          COUNT(DISTINCT CASE WHEN dt < DATE '2026-04-01' AND TRY_CAST(daily_successful_login_count_any_client AS INTEGER) > 0 THEN user_id END),
          COUNT(DISTINCT CASE WHEN dt >= DATE '2026-04-01' AND TRY_CAST(daily_successful_login_count_any_client AS INTEGER) > 0 THEN user_id END)
        FROM read_csv_auto(?, header=true)
        WHERE app_identifier_used = ?
        """,
        [user, YIDONG],
    ).fetchone()
    if not (q2 < q1 and q1 > 0):
        raise SystemExit(f"二季度月活没有低于一季度：{q1}, {q2}")
    named = con.execute(
        """
        SELECT COUNT(*) FROM read_csv_auto(?, header=true, types={'dt': 'VARCHAR'})
        WHERE dt = '20260630' AND enterprise_name = '中移互联网有限公司'
        """,
        [ent],
    ).fetchone()[0]
    if named != 1:
        raise SystemExit("缺少中移互联网有限公司")
    leaked = con.execute(
        """
        SELECT COUNT(*) FROM read_csv_auto(?, header=true, types={'dt': 'VARCHAR'})
        WHERE dt = '20260630' AND enterprise_name_category IN ('1', '2')
          AND (
            enterprise_name LIKE '%中移%' OR enterprise_name LIKE '%移动%'
            OR enterprise_name LIKE '%铁通%' OR enterprise_name LIKE '%宽带%'
          )
        """,
        [ent],
    ).fetchone()[0]
    if leaked:
        raise SystemExit("分类 1 或 2 的名称里出现了内部关键字")


def main() -> None:
    rng = random.Random(2026)
    OUT.mkdir(parents=True, exist_ok=True)
    ents = _build_enterprises(rng)
    _write_enterprises(ents)
    _write_users(_build_users(rng, ents))
    _check()


if __name__ == "__main__":
    main()
