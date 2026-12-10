import { useEffect, useMemo, useRef, useState } from "react";
import { useQa, type AgentCard, type StepLog, type Suggestion, type TimelineNode, type TraceItem } from "./hooks/useQa";
import { ModelPicker } from "./components/ModelPicker";
import { TraceStream } from "./components/TraceStream";
import { SubagentBoard } from "./components/SubagentBoard";
import { ExpertSteps } from "./components/ExpertSteps";
import { EvidenceAnchor } from "./components/EvidenceAnchor";
import { AskCard } from "./components/AskCard";
import { Md } from "./components/Md";
import { LibraryPane, type LibraryKind } from "./components/LibraryPane";

/** 兜底：旧措辞「该 Skill 视角下的主要原因」统一为「该专家的主要结论」。 */
const fixTitle = (s?: string) =>
  (s || "").replace(/该\s*Skill\s*视角下的主要原因/g, "该专家的主要结论");

/** 一轮已经结束的对话。再提问时整段留在上面，不跟当前这一轮混在一起。 */
interface TokenUsage {
  prompt: number;
  completion: number;
  total: number;
}

interface PastTurn {
  question: string;
  error: string;
  timeline: TimelineNode[];
  dispatchAt: number;
  strategyDispatchAt: number;
  agents: Record<string, AgentCard>;
  logs: Record<string, StepLog[]>;
  trace: TraceItem[];
  chatAnswer: string;
  consensus: any[];
  divergences: any[];
  summary: string;
  suggestions: Suggestion[];
  tokens: TokenUsage | null;
  ontologyEnabled: boolean;
  /** 这一轮结束时冻结的本体状态。null 表示这一轮不显示状态句。 */
  statusOn: boolean | null;
}

function supportNames(support: unknown, agents: Record<string, AgentCard>) {
  const ids = Array.isArray(support) ? support : [];
  return ids.map((id) => agents[String(id)]?.skill_name || String(id)).join("、");
}

const STARTER_QUESTIONS = [
  "2026年6月15日，移动办公日活是多少？",
  "2026年1季度和2季度的移动办公月活是多少，变化的原因是什么？有什么策略？",
];

const METRIC_QUESTIONS = [
  "2026年6月30日，移动办公的注册企业数是多少？",
  "2026年6月30日，浙江省的企业数、活跃企业数、活跃人数各是多少？",
  "2026年6月30日，消息功能的日活是多少？",
  "2026年6月，有多少人用过工作台？",
];
const ANALYSIS_QUESTIONS = [
  "2026年1季度和2季度的移动办公月活是多少，变化的原因是什么？有什么策略？",
  "2026年5月和6月各省活跃企业数的排名变化原因是什么？有什么策略？",
  "2026年二季度新建企业数相对一季度变化的原因是什么？有什么策略？",
  "2026年6月AI公务通信的使用企业数相对5月变化的原因是什么？有什么策略？",
];
const CHAT_QUESTIONS = [
  "今天吃什么？",
  "你好，在吗？",
  "周末适合去哪玩？",
  "给我讲个笑话",
];

function pickOne(pool: string[]) {
  return pool[Math.floor(Math.random() * pool.length)];
}

function pickFollowups() {
  return [pickOne(METRIC_QUESTIONS), pickOne(ANALYSIS_QUESTIONS), pickOne(CHAT_QUESTIONS)];
}

function ontologyStatusText(on: boolean) {
  return on ? "已开启知识编译" : "已关闭知识编译，Agent回答可信度降低";
}

/** 问数已经报告数值后，收口那一步的思考不再出现。后面还有正文或工具时保留。 */
function hideReportedFinishThink(items: TimelineNode[]): TimelineNode[] {
  const answerAt = items.reduce((at, node, i) => (node.kind === "answer" ? i : at), -1);
  if (answerAt < 0) return items;
  return items.filter((node, i) => {
    if (node.kind !== "think" || i < answerAt) return true;
    return items.slice(i + 1).some((next) => next.kind !== "think");
  });
}

function ExpertFold({ agent }: { agent: AgentCard }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="expert-fold">
      <button type="button" className="expert-fold-toggle" onClick={() => setOpen((o) => !o)}>
        <span className="expert-badge">{agent.expert_kind === "strategy" ? "运营" : "分析"}</span>
        <span className="expert-fold-name">{agent.skill_name}</span>
        <span className="think-caret">{open ? "收起" : "展开"}</span>
      </button>
      {open && <Md className="expert-conclusion" text={fixTitle(agent.conclusion)} />}
    </div>
  );
}

function TurnThread(props: PastTurn & {
  busy: boolean;
  statusOn?: boolean | null;
  askCard?: any;
  askError?: string;
  askStatus?: string;
  onAskConfirm?: (selected: string[], text: string) => void;
  onAskCancel?: () => void;
  onOpenSkill?: (skillId: string) => void;
  followups?: string[] | null;
  followExpert?: { skillId: string; title: string } | null;
  onPick?: (text: string) => void;
}) {
  const { question, error, busy, timeline, dispatchAt, strategyDispatchAt = 0, agents, logs, trace,
    chatAnswer, summary, suggestions = [], tokens, ontologyEnabled, statusOn,
    askCard, askError, askStatus, onAskConfirm, onAskCancel, onOpenSkill,
    followups, followExpert, onPick } = props;
  const roster = Object.values(agents).filter((a) => a.skill_id !== "query");
  const expertAgents = roster.filter((a) => a.status === "done" && a.conclusion);
  const hasExperts = expertAgents.length > 0;
  const stillRunning = roster.some((a) => a.status === "waiting" || a.status === "running");
  const mainSpoke = Boolean(summary) || !busy;
  const conclusionsReady = hasExperts && !stillRunning && mainSpoke;
  const strategyAt = strategyDispatchAt || 0;
  const beforeNodes = useMemo(() => {
    const slice = dispatchAt > 0 ? timeline.slice(0, dispatchAt) : timeline;
    return dispatchAt > 0 ? slice : hideReportedFinishThink(slice);
  }, [timeline, dispatchAt]);
  const midNodes = useMemo(
    () => (dispatchAt > 0 && strategyAt > dispatchAt ? timeline.slice(dispatchAt, strategyAt) : []),
    [timeline, dispatchAt, strategyAt],
  );
  const afterNodes = useMemo(
    () => (strategyAt > dispatchAt ? timeline.slice(strategyAt) : (dispatchAt > 0 ? timeline.slice(dispatchAt) : [])),
    [timeline, dispatchAt, strategyAt],
  );
  const folded = useMemo(
    () => [...expertAgents].sort((a, b) => (a.expert_kind === "strategy" ? 1 : 0) - (b.expert_kind === "strategy" ? 1 : 0)),
    [expertAgents],
  );
  const showBot = busy || summary || suggestions.length > 0 || hasExperts || timeline.length > 0 || chatAnswer;
  return (
    <>
      <div className="msg msg-user">
        <div className="bubble bubble-user">{question}</div>
      </div>
      {error && <div className="error-box">⚠ {error}</div>}
      {showBot && (
        <div className="msg msg-bot">
          <div className="bubble bubble-bot">
            <TraceStream items={beforeNodes} />
            {chatAnswer && <p className="chat-answer">{chatAnswer}</p>}
            {dispatchAt > 0 && <SubagentBoard agents={agents} logs={logs} trace={trace} kind="analysis" />}
            <TraceStream items={midNodes} />
            {strategyAt > 0 && <SubagentBoard agents={agents} logs={logs} trace={trace} kind="strategy" />}
            <TraceStream items={afterNodes} />
            {hasExperts && summary && (
              <section className="block summary-card">
                <h3>汇总结论</h3>
                <Md className="summary-text" text={fixTitle(summary)} />
              </section>
            )}
            {conclusionsReady && (
              <section className="block">
                <h3>查看各专家的详细分析结论</h3>
                <div className="expert-list">
                  {folded.map((a) => <ExpertFold key={a.skill_id} agent={a} />)}
                </div>
              </section>
            )}
          </div>
        </div>
      )}
      {!busy && !ontologyEnabled && (timeline.length > 0 || chatAnswer || summary || error) && (
        <p className="warn-red">本轮回答未使用知识编译</p>
      )}
      {tokens && (
        <p className="turn-tokens">
          输入 {tokens.prompt.toLocaleString()} tokens · 输出 {tokens.completion.toLocaleString()} tokens
        </p>
      )}
      {followups && followups.length > 0 && onPick && (
        <div className="followups">
          <p>
            {followExpert ? (
              <>
                专家
                <button type="button" className="ask-prompt-link" onClick={() => onOpenSkill?.(followExpert.skillId)}>
                  {followExpert.title}
                </button>
                已经生成好了，你还可以问我：
              </>
            ) : "你还可以问我："}
          </p>
          <div className="examples">
            {followups.map((text) => (
              <button key={text} type="button" onClick={() => onPick(text)}>{text}</button>
            ))}
          </div>
        </div>
      )}
      {askCard && onAskConfirm && onAskCancel && (
        <AskCard ask={askCard} error={askError || ""} onConfirm={onAskConfirm} onCancel={onAskCancel} onOpenSkill={onOpenSkill} />
      )}
      {!askCard && askStatus && <p className="ask-status">{askStatus}</p>}
      {statusOn != null && (
        <>
          <p className={statusOn ? "ontology-banner on" : "ontology-banner off"}>{ontologyStatusText(statusOn)}</p>
          {onPick && (
            <div className="examples">
              {STARTER_QUESTIONS.map((text) => (
                <button key={text} type="button" onClick={() => onPick(text)}>{text}</button>
              ))}
            </div>
          )}
        </>
      )}
    </>
  );
}

export default function App() {
  const q = useQa();
  const [question, setQuestion] = useState("");
  const [sideOpen, setSideOpen] = useState(true);
  const [ontologyOn, setOntologyOn] = useState(true);
  const [panel, setPanel] = useState<LibraryKind | null>(null);
  const [round, setRound] = useState<{ q: string; ontologyEnabled: boolean } | null>(null);
  const [history, setHistory] = useState<PastTurn[]>([]);
  /** 当前这轮已经结束，并且需要在它末尾显示本体状态。下一轮不会自动继承。 */
  const [showLiveStatus, setShowLiveStatus] = useState(false);
  const [followups, setFollowups] = useState<string[] | null>(null);
  // macOS 中文输入法：选词回车会先结束组词，紧接着再来一次 Enter。这一拍不能当成发送。
  const imeLock = useRef(false);
  const wasBusy = useRef(false);
  const toggledDuringRound = useRef(false);
  const listRef = useRef<HTMLDivElement>(null);
  const stickToBottom = useRef(true);

  useEffect(() => {
    const el = listRef.current;
    if (!el) return;
    const onScroll = () => {
      stickToBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 96;
    };
    el.addEventListener("scroll", onScroll, { passive: true });
    return () => el.removeEventListener("scroll", onScroll);
  }, []);

  useEffect(() => {
    const el = listRef.current;
    if (!el || !stickToBottom.current) return;
    el.scrollTop = el.scrollHeight;
  }, [q.timeline, q.summary, q.chatAnswer, q.logs, q.busy, q.tokens, history.length, round, followups]);

  useEffect(() => { q.loadModels(); }, []);

  const followReady = Boolean(round && q.tokens && !q.busy && !q.askCard && !q.askStatus);
  useEffect(() => {
    if (q.busy && !q.askCard && !q.askStatus) {
      setFollowups(null);
      return;
    }
    if (followReady && !followups) setFollowups(pickFollowups());
  }, [followReady, followups, q.busy, q.askCard, q.askStatus]);

  useEffect(() => {
    if (wasBusy.current && !q.busy && round && toggledDuringRound.current) {
      setShowLiveStatus(true);
      toggledDuringRound.current = false;
    }
    wasBusy.current = q.busy;
  }, [q.busy, round]);

  const onOntology = (checked: boolean) => {
    if (checked === ontologyOn) return;
    setOntologyOn(checked);
    q.forgetMemory();
    if (!round) return;
    if (q.busy) toggledDuringRound.current = true;
    else setShowLiveStatus(true);
  };

  const togglePanel = (kind: LibraryKind) => {
    setPanel((current) => (current === kind ? null : kind));
  };

  const submit = () => {
    const text = question.trim();
    if (!text || q.busy) return;
    if (round) {
      setHistory((h) => [...h, {
        question: round.q,
        error: q.error,
        timeline: q.timeline,
        dispatchAt: q.dispatchAt,
        strategyDispatchAt: q.strategyDispatchAt,
        agents: q.agents,
        logs: q.logs,
        trace: q.trace,
        chatAnswer: q.chatAnswer,
        consensus: q.consensus,
        divergences: q.divergences,
        summary: q.summary,
        suggestions: q.suggestions,
        tokens: q.tokens,
        ontologyEnabled: round.ontologyEnabled,
        statusOn: showLiveStatus ? ontologyOn : null,
      }]);
    }
    setShowLiveStatus(false);
    toggledDuringRound.current = false;
    setRound({ q: text, ontologyEnabled: ontologyOn });
    q.ask(text, ontologyOn);
    setQuestion("");
  };

  const onKey = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key !== "Enter" || e.shiftKey) return;
    if (e.nativeEvent.isComposing || e.nativeEvent.keyCode === 229 || imeLock.current) return;
    e.preventDefault();
    submit();
  };

  const hasAnyExpert = Object.values(q.agents).some((a) => a.skill_id !== "query");

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand-block">
          <div className="brand">移动天枢智能问数平台</div>
          <label className="ontology-switch">
            知识编译
            <input
              type="checkbox"
              role="switch"
              aria-label="知识编译"
              checked={ontologyOn}
              disabled={q.busy}
              onChange={(e) => onOntology(e.target.checked)}
            />
          </label>
        </div>
        <div className="topbar-right">
          <nav className="library-nav">
            <button type="button" className={panel === "raw" ? "on" : ""} onClick={() => togglePanel("raw")}>原始数据</button>
            <button type="button" className={panel === "knowledge" ? "on" : ""} onClick={() => togglePanel("knowledge")}>知识编译内容</button>
            <button type="button" className={panel === "skills" ? "on" : ""} onClick={() => togglePanel("skills")}>Skill 介绍</button>
          </nav>
          <ModelPicker models={q.models} model={q.model} onChange={q.setModel} disabled={q.busy} />
        </div>
      </header>

      <div className="workspace">
      <div className={panel ? "chat-layout parked" : "chat-layout"}>
        {/* 主聊天流 */}
        <main className="chat-main">
          <div className="msg-list" ref={listRef}>
            {history.length === 0 && !round && !q.busy && (
              <div className="welcome">
                <h2>我是移动天枢数据飞轮助手</h2>
                <p>我能帮你查询 2026 年上半年移动办公的注册企业、通讯录成员、活跃和消息、工作台使用情况，你可以试着问我。</p>
                <p className={ontologyOn ? "ontology-banner on" : "ontology-banner off"}>{ontologyStatusText(ontologyOn)}</p>
                <div className="examples">
                  {STARTER_QUESTIONS.map((text) => (
                    <button key={text} type="button" onClick={() => setQuestion(text)}>{text}</button>
                  ))}
                </div>
              </div>
            )}

            {history.map((h, i) => (
              <TurnThread key={i} {...h} busy={false} statusOn={h.statusOn} onPick={setQuestion} />
            ))}

            {round && (
              <TurnThread question={round.q} error={q.error} busy={q.busy}
                timeline={q.timeline} dispatchAt={q.dispatchAt} strategyDispatchAt={q.strategyDispatchAt} agents={q.agents}
                logs={q.logs} trace={q.trace} chatAnswer={q.chatAnswer}
                consensus={q.consensus} divergences={q.divergences} summary={q.summary}
                suggestions={q.suggestions}
                tokens={(q.busy && !q.askCard && !q.askStatus) ? null : q.tokens}
                ontologyEnabled={round.ontologyEnabled}
                statusOn={showLiveStatus && !q.busy ? ontologyOn : null}
                askCard={q.askCard} askError={q.askError} askStatus={q.askStatus}
                onAskConfirm={(selected, text) => q.reply(selected, text)}
                onAskCancel={() => q.reply([], "", "cancel")}
                onOpenSkill={q.openSkill}
                followups={followReady ? followups : null}
                followExpert={followReady ? q.created : null}
                onPick={setQuestion} />
            )}

            {!q.keyOk && <div className="warn-box">未检测到 DEEPSEEK_API_KEY，请在后端 .env 配置后重启。</div>}
          </div>

          {/* 底部输入框 */}
          <div className="composer">
            <textarea
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              onCompositionStart={() => { imeLock.current = true; }}
              onCompositionEnd={() => {
                imeLock.current = true;
                window.setTimeout(() => { imeLock.current = false; }, 0);
              }}
              onKeyDown={onKey}
              placeholder="输入经营问题，Enter 发送，Shift+Enter 换行…"
              rows={2}
              disabled={q.busy}
            />
            <button className="send-btn" onClick={submit} disabled={q.busy || !q.keyOk || !question.trim()}>
              {q.busy ? "分析中…" : "发送"}
            </button>
          </div>
        </main>

        {/* 右侧过程窗口（可展开/折叠）：仅放各专家执行步骤与证据，规划思考在主对话流 */}
        <aside className={`side ${sideOpen ? "open" : "closed"}`}>
          <button className="side-toggle" onClick={() => setSideOpen((o) => !o)}>
            {sideOpen ? "◀ 收起过程" : "过程 ▶"}
          </button>
          {sideOpen && (
            <div className="side-body">
              {hasAnyExpert && (
                <section className="side-sec">
                  <h4>各专家执行步骤</h4>
                  <ExpertSteps agents={q.agents} logs={q.logs} trace={q.trace} />
                </section>
              )}

              <section className="side-sec">
                <h4>可验证证据</h4>
                <EvidenceAnchor evidences={q.evidences} />
              </section>

            </div>
          )}
        </aside>
      </div>
      {panel && (
        <LibraryPane kind={panel} sessionId={q.sessionId} onClose={() => setPanel(null)} />
      )}
      </div>
      {q.skillView && (
        <div className="skill-mask" onClick={q.closeSkill}>
          <div className="skill-panel" onClick={(e) => e.stopPropagation()}>
            <div className="skill-panel-head">
              <b>{q.skillView.title}</b>
              <button type="button" onClick={q.closeSkill}>关闭</button>
            </div>
            <pre className="skill-panel-body">{q.skillView.text}</pre>
          </div>
        </div>
      )}
    </div>
  );
}
