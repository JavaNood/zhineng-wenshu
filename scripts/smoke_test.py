"""结构/连通性冒烟测试：不调 LLM，验证本体、技能库、DuckDB 取数、应用可导入。
对齐 D5：不写死标准答案，只校验结构与连通。"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from app.db import init_db, new_cursor
from app.tools import sql_tool
from app.ontology import loader as onto
from app.semantic import loader as sem
from app.skills import loader as skilllib
from app.skills import files as skillfiles
from app.agents.main_react import reject_dispatch
from app.agents.fusion import title_problem, validate_fuse, validate_rename


def _session_skill_roundtrip() -> None:
    assert title_problem("量价拆解与季节节奏归因专家")
    assert title_problem("量价与季节归因专家-小王")
    assert title_problem("量价与季节归因专家-小吴") == ""
    session_id = "smoke-session"
    try:
        skillfiles.write_session_skill(
            session_id, "fuse-1",
            title="量价与季节融合专家-小周",
            description="把量价和季节放在一条步骤里。",
            trigger="活跃变化需要同时看分组和行业",
            expert_role="融合分析",
            instructions="1. 先看季节。\n2. 再做量价闭合。",
            output_schema="季节判断；量价分解",
            validation="先季节后量价",
            parents=["active-status", "industry-region"],
            ancestors=["active-status", "industry-region"],
        )
        base_ids = {item["id"] for item in skilllib.list_skills()}
        assert "fuse-1" not in base_ids
        scoped = {item["id"]: item for item in skilllib.list_skills(session_id)}
        assert "fuse-1" in scoped
        assert "本会话用户融合的专家" in scoped["fuse-1"]["description"]
        assert skilllib.load_skills().get("fuse-1") is None
        card = skilllib.get_skill("fuse-1", session_id)
        assert card and card["scope"] == "session"
        assert card["ancestors"] == ["active-status", "industry-region"]
        skillfiles.set_title(session_id, "fuse-1", "自定义名字")
        assert skilllib.get_skill("fuse-1", session_id)["title"] == "自定义名字"
        assert reject_dispatch(["fuse-1"], session_id) is None
        assert reject_dispatch(["fuse-1", "active-status"], session_id)
        assert reject_dispatch(["active-status"], session_id)
        assert reject_dispatch(
            ["active-status", "channel-source"], session_id) is None
        options = [
            {"kind": "expert", "skill_id": "active-status"},
            {"kind": "expert", "skill_id": "industry-region"},
            {"kind": "text"},
        ]
        assert validate_fuse(["active-status"], "", options)
        assert validate_fuse(
            ["active-status", "industry-region"], "只要行业", options)
        assert validate_fuse(
            ["active-status", "industry-region"], "", options) is None
        assert validate_fuse([], "只保留季节对照", options) is None
        rename_options = [
            {"key": "A", "kind": "choice"},
            {"key": "B", "kind": "text"},
        ]
        assert validate_rename(["A"], "", rename_options) is None
        assert validate_rename(["B"], "", rename_options)
        assert validate_rename(["B"], "新名字", rename_options) is None
        assert validate_rename(["A"], "新名字", rename_options)
        print("[会话技能] 隔离、改名、派工互斥通过")
    finally:
        skillfiles.delete_session_dir(session_id)


def main():
    # 1) 本体校验
    problems = onto.validate_ontology()
    print("[本体校验]", "通过" if not problems else f"问题: {problems}")
    assert not problems, problems

    # 2) 指标对齐
    m = sem.resolve_certified_metric("注册企业数")
    assert m and m["code"] == "registered_enterprise_count" and m.get("expression")
    m2 = sem.resolve_certified_metric("日活")
    assert m2 and m2["code"] == "dau" and m2.get("expression")

    # 3) 技能库加载：基础专家不包含会话目录
    skills = skilllib.list_skills()
    print("[技能库]", [s["id"] for s in skills])
    assert len(skills) == 6
    ops = skilllib.list_skills(kind="strategy")
    assert {item["id"] for item in ops} == {
        "acquire-ops", "activate-ops", "retain-ops", "revenue-ops", "refer-ops",
    }
    assert "acquire-ops" not in {item["id"] for item in skills}
    assert title_problem("获客运营专家-小冉")
    names = {s["name"] for s in skills}
    assert "活跃状态诊断专家-小王" in names
    assert "行业地域诊断专家-小黄" in names
    assert "功能采用诊断专家-小李" in names
    assert "获客渠道诊断专家-小张" in names
    assert "客户端与实名诊断专家-小赵" in names
    assert "账号安全诊断专家-小韩" in names
    _session_skill_roundtrip()

    # 4) DuckDB 真实取数（只读）
    init_db()
    cur = new_cursor()
    r = sql_tool.run_sql(
        "SELECT COUNT(DISTINCT enterprise_id) AS registered_enterprises FROM enterprise_day WHERE dt = '20260630'",
        cursor=cur)
    assert not r["error"] and r["row_count"] == 1 and r["rows"][0]["registered_enterprises"] > 0

    r2 = sql_tool.run_sql(
        """SELECT enterprise_province,
           COUNT(DISTINCT CASE WHEN dt = '20260630' THEN enterprise_id END) AS june,
           COUNT(DISTINCT CASE WHEN dt = '20260331' THEN enterprise_id END) AS march
           FROM enterprise_day
           GROUP BY 1 ORDER BY june DESC""",
        cursor=cur)
    assert not r2["error"] and r2["row_count"] > 0

    # 6) 只读拦截
    bad = sql_tool.run_sql("DROP TABLE enterprise_day")
    print("[只读拦截]", bad["error"])
    assert bad["error"]

    # 7) 应用可导入
    import app.main  # noqa
    print("[应用导入] OK")
    print("\nSMOKE PASS")


if __name__ == "__main__":
    main()
