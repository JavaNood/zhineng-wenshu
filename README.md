# 移动天枢智能问数 · 多专家并行分析 Demo

基于 2026 年上半年移动办公日表（企业日、用户日两张 CSV），演示两件事：本体层与业务语义层分开治理，以及主从 Agent 按官方函数调用查数、派专家、给出可回溯证据。

用户用一句自然语言提问。主 Agent 自己决定查知识、写 SQL、先报告数值、再派专家。分析专家先写计划，再按同一套查数工具取数。需要策略时再派运营专家。每条结论可以回看 SQL 和结果。

> 演示数据由 `scripts/build_tianshu_data.py` 生成，时间窗是 2026-01-01 至 2026-06-30。
> 实现说明见 `docs/开发文档.md`。

## 一、快速启动

### 1. 后端

```bash
cd 智能问数
python3 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt

cp .env.example .env
# 编辑 .env，填入 DEEPSEEK_API_KEY=sk-...

PYTHONPATH=backend uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

后端同时提供 API。若已执行 `npm run build`，同一端口也托管 `frontend/dist`。

### 2. 前端

```bash
cd frontend
npm install
npm run dev          # http://127.0.0.1:5173 ，/api 代理到 8000
```

生产构建：`npm run build`，产物在 `frontend/dist/`。

### 3. 自检

不调用真实模型：

```bash
PYTHONPATH=backend ./.venv/bin/python scripts/smoke_test.py
PYTHONPATH=backend ./.venv/bin/python scripts/graph_smoke.py
```

`smoke_test.py` 校验两层知识、认证指标、六位分析专家和五位运营专家、DuckDB 只读拦截。`graph_smoke.py` 用假模型校验主图路由、专家并行、步数上限和官方 `tool_calls` 协议。

## 二、页面上能看到什么

- 左上角标题下方是「知识编译」开关。默认开启。这一轮还在回答时不能切换，切换只影响之后发出的问题。请求里的字段仍叫 `ontology_enabled`。
- 还没提问时，欢迎语中间显示当前状态：「已开启知识编译」或「已关闭知识编译，Agent回答可信度降低」。
- 回答结束后不自动把这句状态放在该轮末尾。只有用户拨动开关，才出现在这一轮末尾。下一轮不自动继承。
- 知识编译关闭的那一轮，气泡下方有红字「本轮回答未使用知识编译」。开着的轮次没有这句。
- 右上角有三个资料页：「原始数据」「知识编译内容」「Skill 介绍」。原始数据页展示企业日表和用户日表的字段数、文件大小、总行数，并预览前 100 行。
- 每一轮结束显示 `输入 N tokens · 输出 N tokens`。下一行是「你还可以问我：」，三个问题各一类。分析轮等融合取消或改名完成后再出现；改名完成后开头是「专家已经生成好了」。点击问题只填进输入框。再提下一问后，上一轮的数字还在。
- 模型下拉在右上角，白名单是 `deepseek-chat` 与 `deepseek-reasoner`，默认 `deepseek-reasoner`。
- 灰色「思考」来自 `reasoning_content`。黑色步骤是模型写给用户的 `content`。工具名和参数走官方 `tool_calls`，页面上是单独的工具卡片。`finish` 只在服务端收口，不画成工具卡片。寒暄的回复是正文，不把 `finish` 的内部说明再印一遍。

## 三、演示问题

- 问数：`2026年6月15日，移动办公日活是多少？`
- 问数：`2026年6月30日，移动办公的注册企业数是多少？`
- 分析：`2026年1季度和2季度的移动办公月活是多少，变化的原因是什么？有什么策略？`

知识编译开启时，写 SQL 之前要先成功调用 `resolve_certified_metric` 和 `read_sql_plan`。关闭时，这两层工具不可用，先 `describe_schema` 再由模型自己写 SQL。数字是否不同不作为通过条件。

`report` 成功后回到主 Agent，由它判断下一步。需要解释时再 `list_analyze_subagent`、再 `dispatch`；只要数值时调用 `finish`。SQL、报告和派工不放在同一次回复里。代码不按问题里的关键词决定要不要分析。

## 四、目录

```
智能问数/
├── data/Tianshu_Flywheel/          # fact_企业日.csv、fact_用户日.csv
├── ontology/                       # 本体层：实体、值域、关系、策略。不含聚合公式
│   ├── entities.yaml
│   ├── value_domains.yaml
│   ├── relations.yaml
│   └── policies.yaml
├── semantic/                       # 业务语义层：逻辑数据集、认证指标、SQL 规划约束
│   ├── logical_datasets.yaml
│   ├── certified_metrics.yaml
│   └── sql_planner.yaml
├── skills/                         # 六位分析专家、五位运营专家；会话融合在 skills/_session/
│   ├── active-status/              # 活跃状态诊断专家-小王
│   ├── industry-region/            # 行业地域诊断专家-小黄
│   ├── feature-adoption/           # 功能采用诊断专家-小李
│   ├── channel-source/             # 获客渠道诊断专家-小张
│   ├── client-identity/            # 客户端与实名诊断专家-小赵
│   ├── account-security/           # 账号安全诊断专家-小韩
│   ├── acquire-ops/                # 获客运营专家-小冉
│   ├── activate-ops/               # 激活运营专家-小许
│   ├── retain-ops/                 # 留存运营专家-小刘
│   ├── revenue-ops/                # 变现运营专家-小宋
│   └── refer-ops/                  # 传播运营专家-小邓
├── backend/app/
│   ├── main.py                     # FastAPI、SSE、静态页
│   ├── llm.py                      # DeepSeek 流式：reasoning_content / content / tool_calls
│   ├── db.py                       # DuckDB 视图别名
│   ├── ontology/loader.py
│   ├── semantic/loader.py
│   ├── tools/                      # batch.py 批处理门闩，schemas.py 官方函数定义
│   └── agents/                     # 在线主图 orchestrator → main_react；专家 plan_execute
├── frontend/                       # React + Vite + TS
├── scripts/smoke_test.py
├── scripts/graph_smoke.py
└── docs/开发文档.md
```

DuckDB 视图：`enterprise_day`、`user_day`。

## 五、认证口径

口径只存在 `semantic/certified_metrics.yaml`。提示词不预写公式。知识编译开启时，模型通过 `resolve_certified_metric` 读取。

- 注册企业数：指定日期的 `enterprise_id` 去重
- 通讯录成员数分段：同一天按 `enterprise_user_count` 是否达到 1 万分别去重
- 新建企业数：`create_time` 落在窗口内再去重
- 活跃企业数：窗口最后一天 `enterprise_active_group = 'active'`
- 活跃用户数：窗口最后一天 `user_active_group = '2'`
- 日活：当天登录次数大于 0 且客户端为移动办公的用户去重
- 月活：窗口内至少一天满足日活条件的用户去重
- 消息功能使用人数、工作台使用人数：对应次数字段大于 0 的用户去重
- AI公务通信使用企业数：`ai_official_comm_user_cnt > 0` 的企业去重
- 订购SKU个数：只汇总当天 `purchase_dtl`，不用历史累计

`sql_planner.yaml` 只写来源表、时间列、允许的关系、扇出注意。不写现成的 `SELECT`。

## 六、硬约束

- 一次模型回复最多 4 个函数。超过的不执行，并以 `role: tool` 返回「未执行」和原因。主循环按回复次数计，上限 32 次。
- 子 Agent 并行不超过 3。单个专家按回复次数计，上限 30。计划控制在 6 步以内，最多 10 步。一步计划一次成功查询。做完 6 步提醒收拢，第 10 步后只写结论。计划还没做完时，连续 8 轮没有新 SQL 就停止该专家，改计划不算新 SQL，不伪造结论。超限停在已有证据上，不补写完成。谁先做完，卡片就先标成已完成。
- SQL 只允许只读 `SELECT`。写操作在工具层拒绝。
- 查询和报告只覆盖用户点名的指标、时间和维度。原因、变化、诊断交给专家，主 Agent 不用额外 SQL 自己拆。
- 同一页面里连续提问共用一个 `session_id`。下一问带上最近 4 条已确认事实（原问、报告、寒暄或汇总），不带工具轨迹。融合专家只留在这个会话的 `skills/_session/<session_id>/`。刷新或关闭页面时通知服务端删除。
- 不预设业务数字，不用正则把某次演示答案写死。
