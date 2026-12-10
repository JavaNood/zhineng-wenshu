import { useEffect, useState } from "react";

export type LibraryKind = "raw" | "knowledge" | "skills";

interface TableMeta {
  id: string;
  label: string;
  file: string;
  note: string;
}

interface Preview extends TableMeta {
  columns: string[];
  rows: string[][];
  shown: number;
  cap: number;
  size_label?: string;
  row_count?: number;
  error?: string;
}

interface EntityCard {
  name: string;
  grain: string;
  description: string;
  identifier: string;
  attributes: { name: string; desc: string }[];
}

interface Knowledge {
  entities: EntityCard[];
  relations: { id: string; from: string; to: string; type: string }[];
  domains: { name: string; entity: string; attribute: string; closed: boolean; values: string[] }[];
  policies: { id: string; summary: string; text: string }[];
  metrics: { code: string; name: string; expression: string; unit: string; synonyms: string[]; dataset: string }[];
  plans: { metric: string; dataset: string; time_column: string; fanout: string }[];
}

function CompileFlow({ pack }: { pack: Knowledge }) {
  const names = pack.entities.map((item) => item.name).join("、");
  const attrs = pack.entities.reduce((sum, item) => sum + item.attributes.length, 0);
  const sample = pack.metrics.find((item) => item.name === "注册企业数") || pack.metrics[0];
  const steps: { layer: "raw" | "onto" | "sem"; no: string; title: string; text: string }[] = [
    { layer: "raw", no: "STEP 1", title: "原始资料", text: "企业日表、用户日表两张 CSV。窗口是 2026-01-01 到 2026-06-30，字段原样保留。" },
    { layer: "onto", no: "STEP 2", title: "识别业务对象", text: `按粒度划分 ${pack.entities.length} 个实体：${names}。` },
    { layer: "onto", no: "STEP 3", title: "梳理属性含义", text: `${attrs} 个属性逐一写明业务含义。字段名对应含义，不写聚合公式。` },
    { layer: "onto", no: "STEP 4", title: "登记关系与值域", text: `${pack.relations.length} 条关系，${pack.domains.length} 个值域。封闭枚举写全，开放值域指向来源列。` },
    { layer: "onto", no: "STEP 5", title: "沉淀策略规则", text: `${pack.policies.length} 条治理策略。只写规则，例如只走已登记关系、取数必须引用认证指标。` },
    { layer: "sem", no: "STEP 6", title: "登记指标与公式", text: `${pack.metrics.length} 个认证指标逐条写清算法。${sample ? `例：${sample.name} = ${sample.expression}` : ""}` },
    { layer: "sem", no: "STEP 7", title: "补别名、单位与数据集", text: "每个指标登记同义词、单位，以及它落在哪张逻辑数据集上。" },
    { layer: "sem", no: "STEP 8", title: "落成 SQL 规划约束", text: `${pack.plans.length} 条规划。只下发可执行约束，不给现成 SQL。` },
  ];
  return (
    <article className="lib-card compile-card">
      <h3>一、提炼过程</h3>
      <p className="lib-muted">八步把原始字段编译成可查、可回溯的知识。其中四步立起本体：这个数是什么、和谁有关。三步固定语义：这个数怎么算、能不能复现。</p>
      <div className="compile-legend">
        <span className="lg onto">本体 · 业务对象、属性、关系、值域与治理规则</span>
        <span className="lg sem">语义 · 认证指标的口径、别名、单位与 SQL 约束</span>
      </div>
      <div className="compile-flow">
        {steps.map((step) => (
          <div key={step.no} className={`compile-step ${step.layer}`}>
            <span className="no">{step.no}</span>
            {step.layer !== "raw" && <em className="bdg">{step.layer === "onto" ? "本体" : "语义"}</em>}
            <b>{step.title}</b>
            <span>{step.text}</span>
          </div>
        ))}
      </div>
      <p className="compile-note">本体负责对象、属性、关系、值域与规则。语义负责指标口径与 SQL 约束。问数时按这两层取用，口径不写死在提示词里。</p>
      <div className="compile-stat">
        <span><b>{pack.entities.length}</b> 个实体</span>
        <span><b>{attrs}</b> 个属性</span>
        <span><b>{pack.relations.length}</b> 条关系</span>
        <span><b>{pack.domains.length}</b> 个值域</span>
        <span><b>{pack.policies.length}</b> 条策略</span>
        <span><b>{pack.metrics.length}</b> 个认证指标</span>
      </div>
    </article>
  );
}

interface SkillCard {
  id: string;
  title: string;
  description: string;
  trigger: string;
  expert_role: string;
  instructions: string;
  expert_kind: string;
  scope: string;
}

interface SkillPack {
  analysis: SkillCard[];
  strategy: SkillCard[];
  fused: SkillCard[];
}

const PAGE = 20;

async function loadJson<T>(url: string): Promise<T> {
  const response = await fetch(url);
  if (!response.ok) throw new Error("加载失败");
  return response.json();
}

function RawView() {
  const [tables, setTables] = useState<TableMeta[]>([]);
  const [active, setActive] = useState("");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [page, setPage] = useState(0);
  const [error, setError] = useState("");

  useEffect(() => {
    loadJson<{ tables: TableMeta[] }>("/api/library/tables")
      .then((data) => setTables(data.tables || []))
      .catch(() => setError("表清单没有加载出来"));
  }, []);

  const open = (id: string) => {
    setActive(id);
    setPage(0);
    setPreview(null);
    setError("");
    loadJson<Preview>(`/api/library/preview/${id}`)
      .then(setPreview)
      .catch(() => setError("这张表没有加载出来"));
  };

  const rows = preview?.rows || [];
  const pages = Math.max(1, Math.ceil(rows.length / PAGE));
  const slice = rows.slice(page * PAGE, page * PAGE + PAGE);

  return (
    <div className="lib-grid">
      <aside className="lib-side">
        <h3>数据表</h3>
        {tables.map((table) => (
          <button
            key={table.id}
            type="button"
            className={active === table.id ? "lib-file on" : "lib-file"}
            onClick={() => open(table.id)}
          >
            <b>{table.label}</b>
            <span>{table.note}</span>
          </button>
        ))}
        <p className="lib-tip">点击表名加载。每张表只取前 100 行，用来看字段和样例，不把整表拉到页面上。</p>
      </aside>
      <section className="lib-main">
        {!active && <p className="lib-empty">从左侧选择一张表</p>}
        {error && <p className="lib-empty">{error}</p>}
        {preview && !preview.error && (
          <>
            <div className="lib-meta">
              <b>{preview.label}</b>
              <span>{preview.file}</span>
              <span>
                {preview.columns.length} 个字段
                {preview.size_label ? ` ${preview.size_label}，${(preview.row_count ?? 0).toLocaleString("zh-CN")}行` : ""}
              </span>
              <span>展示 {preview.shown} 行</span>
            </div>
            <div className="lib-table-wrap">
              <table>
                <thead>
                  <tr>{preview.columns.map((name) => <th key={name}>{name}</th>)}</tr>
                </thead>
                <tbody>
                  {slice.map((row, index) => (
                    <tr key={index}>
                      {row.map((cell, cellIndex) => <td key={cellIndex}>{cell}</td>)}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {pages > 1 && (
              <div className="lib-pager">
                <button type="button" disabled={page === 0} onClick={() => setPage((n) => n - 1)}>上一页</button>
                <span>第 {page + 1} / {pages} 页</span>
                <button type="button" disabled={page + 1 >= pages} onClick={() => setPage((n) => n + 1)}>下一页</button>
              </div>
            )}
          </>
        )}
        {preview?.error && <p className="lib-empty">{preview.error}</p>}
      </section>
    </div>
  );
}

function KnowledgeView() {
  const [pack, setPack] = useState<Knowledge | null>(null);
  const [tab, setTab] = useState<"entity" | "rel" | "policy" | "metric">("entity");
  const [error, setError] = useState("");

  useEffect(() => {
    loadJson<Knowledge>("/api/library/knowledge")
      .then(setPack)
      .catch(() => setError("知识编译内容没有加载出来"));
  }, []);

  if (error) return <p className="lib-empty">{error}</p>;
  if (!pack) return <p className="lib-empty">正在读取已编译的本体和语义…</p>;

  const layer = tab === "metric" ? "sem" : "onto";
  return (
    <div className="lib-stack">
      <CompileFlow pack={pack} />
      <article className="lib-card">
        <h3>二、提炼结果</h3>
        <p className="lib-muted">本体在前，语义在后。本体是对象和规则，语义是口径和计算约束。</p>
        <div className="compile-legend">
          <span className="lg onto">本体 · 对象、属性、关系、值域与策略</span>
          <span className="lg sem">语义 · 认证指标的口径与 SQL 约束</span>
        </div>
        <div className={`compile-banner ${layer}`}>
          <b>{layer === "onto" ? "本体" : "语义"}</b>
          <span>{layer === "onto" ? "这一页只描述业务对象和规则，不写聚合公式。" : "这一页只登记口径怎么算、落在哪张表，不重写对象定义。"}</span>
        </div>
      <div className="lib-tabs">
        <button type="button" className={tab === "entity" ? "on" : ""} onClick={() => setTab("entity")}><i>本体</i>实体属性</button>
        <button type="button" className={tab === "rel" ? "on" : ""} onClick={() => setTab("rel")}><i>本体</i>关系与值域</button>
        <button type="button" className={tab === "policy" ? "on" : ""} onClick={() => setTab("policy")}><i>本体</i>策略规则</button>
        <button type="button" className={tab === "metric" ? "on sem" : "sem"} onClick={() => setTab("metric")}><i>语义</i>认证指标</button>
      </div>
      </article>
      {tab === "entity" && pack.entities.map((entity) => (
        <article key={entity.name} className="lib-card">
          <h3>{entity.name}</h3>
          <p>{entity.description}</p>
          <p className="lib-muted">{entity.grain}{entity.identifier ? ` · 标识 ${entity.identifier}` : ""}</p>
          <table>
            <thead><tr><th>属性</th><th>含义</th></tr></thead>
            <tbody>
              {entity.attributes.map((attr) => (
                <tr key={attr.name}><td>{attr.name}</td><td>{attr.desc}</td></tr>
              ))}
            </tbody>
          </table>
        </article>
      ))}
      {tab === "rel" && (
        <>
          <article className="lib-card">
            <h3>关系</h3>
            <table>
              <thead><tr><th>关系</th><th>从</th><th>到</th><th>类型</th></tr></thead>
              <tbody>
                {pack.relations.map((item) => (
                  <tr key={item.id}><td>{item.id}</td><td>{item.from}</td><td>{item.to}</td><td>{item.type}</td></tr>
                ))}
              </tbody>
            </table>
          </article>
          <article className="lib-card">
            <h3>值域</h3>
            {pack.domains.map((item) => (
              <p key={item.name}><b>{item.name}</b> · {item.entity}.{item.attribute} · {item.values.join("、")}</p>
            ))}
          </article>
        </>
      )}
      {tab === "policy" && pack.policies.map((item) => (
        <article key={item.id} className="lib-card">
          <h3>{item.summary}</h3>
          <p className="lib-muted">{item.id}</p>
          <p>{item.text}</p>
        </article>
      ))}
      {tab === "metric" && pack.metrics.map((item) => (
        <article key={item.code} className="lib-card">
          <h3>{item.name}</h3>
          <p className="lib-muted">{item.code}{item.unit ? ` · ${item.unit}` : ""}{item.dataset ? ` · ${item.dataset}` : ""}</p>
          <p>{item.expression}</p>
          {item.synonyms.length > 0 && <p className="lib-muted">也叫 {item.synonyms.join("、")}</p>}
        </article>
      ))}
      {tab === "metric" && (
        <article className="lib-card">
          <h3>SQL 规划约束</h3>
          <p className="lib-muted">语义层的最后一步。只约束怎么取，不提供现成 SELECT。</p>
          {pack.plans.map((item) => (
            <p key={item.metric}><b>{item.metric}</b> · {item.dataset}{item.time_column ? ` · 时间列 ${item.time_column}` : ""}{item.fanout ? ` · ${item.fanout}` : ""}</p>
          ))}
        </article>
      )}
    </div>
  );
}

function SkillGroup({ title, note, items, onOpen }: {
  title: string;
  note: string;
  items: SkillCard[];
  onOpen: (card: SkillCard) => void;
}) {
  return (
    <section className="lib-card">
      <h3>{title}</h3>
      <p className="lib-muted">{note}</p>
      {items.length === 0 && <p className="lib-muted">还没有。</p>}
      <div className="lib-skill-grid">
        {items.map((item) => (
          <button key={item.id} type="button" className="lib-skill" onClick={() => onOpen(item)}>
            <b>{item.title}</b>
            <span>{item.description}</span>
          </button>
        ))}
      </div>
    </section>
  );
}

function SkillsView({ sessionId }: { sessionId: string }) {
  const [pack, setPack] = useState<SkillPack | null>(null);
  const [picked, setPicked] = useState<SkillCard | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    const query = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : "";
    loadJson<SkillPack>(`/api/library/skills${query}`)
      .then(setPack)
      .catch(() => setError("技能介绍没有加载出来"));
  }, [sessionId]);

  if (error) return <p className="lib-empty">{error}</p>;
  if (!pack) return <p className="lib-empty">正在读取技能…</p>;

  return (
    <div className="lib-skill-layout">
      <div className="lib-stack">
        <SkillGroup
          title="分析专家"
          note="解释指标为什么变化。基础六位已经准备好，点开看取数方法。"
          items={pack.analysis}
          onOpen={setPicked}
        />
        <SkillGroup
          title="运营专家"
          note="分析落地之后，按获客、激活、留存、变现、传播给出动作。"
          items={pack.strategy}
          onOpen={setPicked}
        />
        <SkillGroup
          title="本会话融合的专家"
          note="这一会话里融合出来的专家会在这里出现。换一问之后再打开，就能看到新的。"
          items={pack.fused}
          onOpen={setPicked}
        />
      </div>
      {picked && (
        <aside className="lib-drawer">
          <div className="lib-drawer-head">
            <b>{picked.title}</b>
            <button type="button" onClick={() => setPicked(null)}>关闭</button>
          </div>
          <p>{picked.expert_role}</p>
          <p className="lib-muted">何时使用：{picked.trigger}</p>
          <pre>{picked.instructions}</pre>
        </aside>
      )}
    </div>
  );
}

const TITLES: Record<LibraryKind, string> = {
  raw: "原始数据展示",
  knowledge: "知识编译内容",
  skills: "Skill 介绍",
};

export function LibraryPane({
  kind, sessionId, onClose,
}: {
  kind: LibraryKind;
  sessionId: string;
  onClose: () => void;
}) {
  return (
    <section className="library-pane">
      <header className="library-head">
        <h2>{TITLES[kind]}</h2>
        <button type="button" onClick={onClose}>返回问数</button>
      </header>
      {kind === "raw" && <RawView />}
      {kind === "knowledge" && <KnowledgeView />}
      {kind === "skills" && <SkillsView sessionId={sessionId} />}
    </section>
  );
}
