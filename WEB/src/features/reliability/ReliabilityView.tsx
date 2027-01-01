import React from "react";
import {
  AlertCircle, AlertTriangle, CheckCircle2, ChevronDown, Clock3, Copy, Database,
  Download, HardDrive, Layers3, Map as MapIcon, MapPin, RefreshCcw, Search,
  Server, ShieldCheck, ShieldAlert, XCircle
} from "lucide-react";
import {
  fetchCapabilities, fetchOperationsProgress, fetchQuality, probeSourceHealth,
  type OperationsProgress, type QualitySnapshot,
} from "../../lib/api";
import { fetchReliabilitySources, fetchReliabilitySummary } from "./api";
import type { ReliabilitySource, ReliabilitySummary } from "./api";
import { moscowTimestamp, relativeTimestamp, timestampEpoch } from "./format";
import { sourceProblemMessage } from "./sourceMessages";
import "./reliability.css";
import { SalesPanel } from "./SalesPanel";
import { PublicationFieldPages } from "./PublicationFieldPages";
import { TradeFormQuality } from "./TradeFormQuality";
import type { SalesSnapshot } from "./api";

const ru = new Intl.NumberFormat("ru-RU");
const n = (value: number | null | undefined): string => typeof value === "number" && Number.isFinite(value) ? ru.format(value) : "—";
const pct = (value: number | null | undefined): string => typeof value === "number" && Number.isFinite(value) ? value.toLocaleString("ru-RU", { maximumFractionDigits: 1 }) + "%" : "—";
const moscow = moscowTimestamp;
const age = relativeTimestamp;
const labels: Record<string, string> = {
  acceptance_complete: "Приём заявок: пройден",
  healthy: "Норма", degraded: "Ограничения", failed: "Ошибка", paused: "На паузе",
  not_checked: "Нет проверки", fresh: "Актуально", delayed: "Есть задержка",
  stale: "Устарело", missing: "Нет полного снимка", running: "Выполняется",
  queued: "В очереди", partial: "Частично", success: "Успешно", completed: "Завершено",
  closed: "Соединение разрешено", open: "Временно отключён",
  half_open: "Проверка восстановления", network_wait: "Ожидание сети", complete: "Полный снимок",
  previous_complete: "Есть предыдущий полный снимок", incomplete: "Неполная попытка",
  not_attempted: "Не запускался", retired: "Выведен из эксплуатации",
  manual_pause: "Ручная пауза", global_circuit_cooldown: "Общая сетевая защитная пауза",
  source_circuit_cooldown: "Защитная пауза источника", retry_cooldown: "Ожидание повтора",
  access_guard_unavailable: "Проверка доступа недоступна", access_limited: "Доступ ограничен",
};
export const statusLabel = (status: string | null | undefined) => status ? labels[status] || "Неизвестно" : "Нет данных";
export const sourceSeverity = (status: string) => ({ failed: 0, degraded: 1, paused: 2, not_checked: 3, healthy: 4 }[status] ?? 5);
export const sourceNeedsAttention = (source: ReliabilitySource): boolean => source.configured && !source.paused && source.overall_status !== "paused" && source.overall_status !== "healthy";

type Filter = "all" | "configured" | "healthy" | "degraded" | "failed" | "paused" | "not_checked";
type JournalFilter = "all" | "errors" | "sources" | "geo";
const qualityItems: Array<[string, string, "bad" | "warn" | "neutral"]> = [
  ["missing_address", "Нет адреса", "bad"],
  ["missing_cadastre", "Нет кадастра", "warn"],
  ["missing_price", "Нет цены", "warn"],
  ["unknown_status", "Неизвестный статус", "warn"],
  ["missing_region", "Нет региона", "warn"],
  ["missing_url", "Нет ссылки на источник", "warn"],
  ["non_positive_price", "Неположительная цена", "bad"],
];

function Dot({ tone }: { tone: string }) {
  return <span aria-hidden="true" className={"rel-dot rel-dot--" + tone} />;
}
function StatCard({ icon, label, value, sub, onClick }: {
  icon: React.ReactNode; label: string; value: string; sub: string; onClick?: () => void;
}) {
  const content = <><span className="rel-statIcon">{icon}</span><span className="rel-statBody"><span>{label}</span><strong>{value}</strong><small>{sub}</small></span></>;
  return onClick ? <button className="rel-stat rel-stat--button" onClick={onClick}>{content}</button> : <div className="rel-stat">{content}</div>;
}
const moveTo = (id: string) => document.getElementById(id)?.scrollIntoView({ behavior: "smooth", block: "start" });

function useReliabilityModel({ refreshToken, role }: { refreshToken: number; role: string }) {
  const [summary, setSummary] = React.useState<ReliabilitySummary | null>(null);
  const [sourceData, setSourceData] = React.useState<Awaited<ReturnType<typeof fetchReliabilitySources>>>();
  const [sources, setSources] = React.useState<ReliabilitySource[]>([]);
  const [sales, setSales] = React.useState<SalesSnapshot>();
  const [operations, setOperations] = React.useState<OperationsProgress | null>(null);
  const [history, setHistory] = React.useState<QualitySnapshot | null>(null);
  const [historyChecked, setHistoryChecked] = React.useState(false);
  const [backgroundJobs, setBackgroundJobs] = React.useState(false);
  const [loading, setLoading] = React.useState(true);
  const [refreshing, setRefreshing] = React.useState(false);
  const [actionFailure, setFailure] = React.useState("");
  const [staleBlocks, setStaleBlocks] = React.useState<string[]>([]);
  const failure = actionFailure || (staleBlocks.length ? "Не удалось обновить: " + staleBlocks.join(", ") + ". Последние полученные значения сохранены и помечены устаревшими." : "");
  const [action, setAction] = React.useState("");
  const [sourceFilter, setSourceFilter] = React.useState<Filter>("all");
  const [sourceQuery, setSourceQuery] = React.useState("");
  const [sortBy, setSortBy] = React.useState("severity");
  const [expanded, setExpanded] = React.useState<string[]>([]);
  const [showAllProblems, setShowAllProblems] = React.useState(false);
  const [journalFilter, setJournalFilter] = React.useState<JournalFilter>("all");
  const historyFetchedAt = React.useRef(0);
  const requestVersion = React.useRef(0);

  const load = React.useCallback(async () => {
    const version = ++requestVersion.current;
    setRefreshing(true);
    setFailure("");
    const readHistory = historyFetchedAt.current === 0 || Date.now() - historyFetchedAt.current >= 300_000;
    const names = ["Состояние", "Источники", "Журнал", "Доступность операций", "Историческая база"];
    async function update<T>(request: Promise<T>, label: string, accept: (value: T) => void) {
      let succeeded = false;
      try {
        const value = await request;
        if (version !== requestVersion.current) return;
        accept(value);
        succeeded = true;
      } catch { /* Preserve the last successful value for this block. */ }
      if (version !== requestVersion.current) return;
      setStaleBlocks(previous => names.filter(name => name === label ? !succeeded : previous.includes(name)));
      if (label === "Историческая база") setHistoryChecked(true);
    }
    const core = [
      update(fetchReliabilitySummary(), names[0], setSummary),
      update(fetchReliabilitySources(), names[1], value => { setSourceData(value); setSources(value.items); setSales(value.sales); }),
    ];
    // Legacy journal/history endpoints can be slow. They must not hold the
    // aggregate dashboard, source table or manual refresh button hostage.
    const additional = [
      update(fetchOperationsProgress(), names[2], setOperations),
      update(fetchCapabilities(), names[3], value => setBackgroundJobs(Boolean(value.background_jobs))),
    ];
    if (readHistory) {
      additional.push(update(fetchQuality(), names[4], value => {
        setHistory(value);
        historyFetchedAt.current = Date.now();
      }));
    }
    await Promise.all(core);
    if (version === requestVersion.current) {
      setLoading(false);
      setRefreshing(false);
    }
    await Promise.all(additional);
  }, []);

  React.useEffect(() => {
    void load();
    const resume = () => { if (!document.hidden) void load(); };
    document.addEventListener("visibilitychange", resume);
    const timer = window.setInterval(resume, 30_000);
    return () => { document.removeEventListener("visibilitychange", resume); window.clearInterval(timer); requestVersion.current += 1; };
  }, [load, refreshToken]);

  const geo = summary?.geo;
  const validatedGeo = geo?.input_validated_coordinates ?? geo?.geocoded;
  const validatedPercent = geo?.input_validated_percent ?? geo?.percent;
  const map = summary?.map;
  const integrity = summary?.integrity;
  const host = summary?.host;
  const quality = summary?.data_quality;
  const qualityCounts: Record<string, number | undefined> = {
    missing_address: quality?.missing_address, missing_cadastre: quality?.missing_cadastre,
    missing_price: quality?.missing_price, unknown_status: quality?.unknown_status,
    missing_region: quality?.missing_region, missing_url: quality?.missing_url,
    non_positive_price: quality?.non_positive_price,
  };
  const counters = sourceData?.configured_total != null ? sourceData : summary?.sources;
  const sourceTime = sourceData?.generated_at;
  const configured = counters?.configured_total ?? null;
  const stable = counters?.healthy ?? null;
  const degraded = counters?.degraded ?? 0;
  const failed = counters?.failed ?? 0;
  const paused = counters?.paused_total ?? 0;
  const notChecked = counters?.not_checked ?? 0;
  const count = configured ?? 0;
  const stableRatio = count ? (stable ?? 0) / count * 100 : 0;
  const partialRatio = count ? degraded / count * 100 : 0;
  const failedRatio = count ? failed / count * 100 : 0;
  const sourceDonut = "conic-gradient(#2bb950 0 " + stableRatio + "%, #ffc928 " + stableRatio + "% " + (stableRatio + partialRatio) + "%, #f34d52 " + (stableRatio + partialRatio) + "% " + (stableRatio + partialRatio + failedRatio) + "%, #cdd4e1 " + (stableRatio + partialRatio + failedRatio) + "% 100%)";
  const health = summary?.system.status;
  const statusTone = health === "ok" ? "ok" : health === "incident" ? "bad" : health === "degraded" ? "warn" : "unknown";
  const systemTitle = health === "ok" ? "Система работает стабильно" : health === "incident" ? "Требуется вмешательство" : health === "degraded" ? "Система работает с ограничениями" : "Нет свежей проверки";
  const attention = sources.filter(sourceNeedsAttention).sort((a, b) =>
    sourceSeverity(a.overall_status) - sourceSeverity(b.overall_status)
    || timestampEpoch(a.last_success_at) - timestampEpoch(b.last_success_at));
  const dateSourceRows = Object.entries(integrity?.date_invariants_by_source || {})
    .sort(([, a], [, b]) => (b.affected_source_lots || 0) - (a.affected_source_lots || 0));
  const dateSourceSummary = dateSourceRows.slice(0, 3)
    .map(([source, row]) => source + ": " + n(row.affected_source_lots)).join(", ");
  const dateAffectedCount = integrity?.date_invariants_affected_source_lots;
  const invariantMessage = [
    (integrity?.active_and_archived || 0) > 0 ? "Активные и архивные одновременно: " + n(integrity?.active_and_archived) : "",
    (integrity?.date_invariants || 0) > 0
      ? "Нарушений дат: " + n(integrity?.date_invariants)
        + (typeof dateAffectedCount === "number" ? "; затронуто лотов: " + n(dateAffectedCount) : "")
        + (dateSourceSummary ? "; источники: " + dateSourceSummary : "")
      : "",
  ].filter(Boolean).join("; ") || "Нарушены инварианты статусов или дат";
  const problems = [
    ...(map && !map.ok ? [{ id: "map-delivery", name: "Доставка карты", message: map.delivery_status === "failed" ? "Обнаружена проблема набора или доставки карты" : integrity?.status === "error" ? "Сверка временно недоступна; ожидается повтор" : integrity?.checked === false ? "Сверка карты и целостности выполняется" : "Публичная доставка не подтверждена", severity: map.delivery_status === "failed" ? "bad" : "warn", at: map.checked_at || null }] : []),
    ...(host?.backup_healthy === false ? [{ id: "backup", name: "Резервная копия", message: "Нет подтверждённого успешного восстановления", severity: "bad", at: null }] : []),
    ...((integrity?.active_and_archived || 0) > 0 || (integrity?.date_invariants || 0) > 0 ? [{ id: "invariants", name: "Целостность БД", message: invariantMessage, severity: "bad", at: null }] : []),
    ...attention.map(s => ({
      id: s.canonical_id, name: s.display_name_ru, message: sourceProblemMessage(s) || ("Полный снимок: " + statusLabel(s.coverage_status) + "; данные: " + statusLabel(s.freshness_status)),
      severity: s.overall_status === "failed" ? "bad" : "warn",
      at: s.last_failure_at || s.last_attempt_at,
    })),
    ...(host?.runner_healthy === false ? [{ id: "runner", name: "Диагностика Runner", message: "Нет свежей проверки; это не означает, что Runner выключен", severity: "warn", at: null }] : []),
  ];
  const filteredSources = sources.filter(s => {
    if (sourceFilter === "configured" && !s.configured) return false;
    if (!["all", "configured"].includes(sourceFilter) && s.overall_status !== sourceFilter) return false;
    return [s.display_name_ru, s.canonical_id, ...s.aliases].join(" ").toLocaleLowerCase("ru-RU").includes(sourceQuery.trim().toLocaleLowerCase("ru-RU"));
  }).sort((a, b) => sortBy === "name" ? a.display_name_ru.localeCompare(b.display_name_ru, "ru")
    : sortBy === "latest" ? timestampEpoch(b.last_attempt_at) - timestampEpoch(a.last_attempt_at)
    : sourceSeverity(a.overall_status) - sourceSeverity(b.overall_status) || a.display_name_ru.localeCompare(b.display_name_ru, "ru"));
  const filterTabs: Array<[Filter, string, number]> = [
    ["all", "Все", sources.length], ["configured", "Настроенные", count],
    ["healthy", "Стабильные", sources.filter(s => s.overall_status === "healthy").length],
    ["degraded", "Частичные", sources.filter(s => s.overall_status === "degraded").length],
    ["failed", "С ошибками", sources.filter(s => s.overall_status === "failed").length],
    ["paused", "На паузе", sources.filter(s => s.overall_status === "paused").length],
  ];
  const journal = (operations?.journal || []).filter(item =>
    journalFilter === "all" || (journalFilter === "errors" && ["failed", "error"].includes(item.status))
    || (journalFilter === "sources" && item.kind === "sync") || (journalFilter === "geo" && item.kind === "geocoding"));
  const exportPayload = () => ({
    schema_version: 1, generated_at: summary?.generated_at || null,
    system: summary?.system || null,
    source_counts: counters ? { configured_total: configured, healthy: stable, degraded, failed, paused_total: paused, not_checked: notChecked } : null, sources_at: sourceTime,
    sources: sources.map(s => ({
      canonical_id: s.canonical_id, display_name_ru: s.display_name_ru, aliases: s.aliases,
      configured: s.configured, overall_status: s.overall_status, freshness_status: s.freshness_status,
      coverage_status: s.coverage_status, last_success_at: s.last_success_at,
      last_complete_success_at: s.last_complete_success_at, retry_overdue: s.retry_overdue,
      current_error: s.current_error?.slice(0, 300) || null,
    })),
    geo: geo ? { total: geo.total, geocoded: validatedGeo, percent: validatedPercent, raw_db_points: geo.input_raw_db_points, precision_review: geo.input_precision_review, actionable: geo.actionable_remaining, deferred_no_match: geo.deferred_no_match, deferred_validation: geo.deferred_validation, network_wait: geo.network_wait } : null,
    map: map ? { dataset_version: map.dataset_version, point_count: map.point_count, ok: map.ok, published_at: map.published_at, checked_at: map.checked_at, delivery_status: map.delivery_status, delivery_mode: map.delivery_mode, db_ok: map.db_ok, dataset_ok: map.dataset_ok, s3_manifest_ok: map.s3_manifest_ok, public_ok: map.public_ok, point_count_matches: map.point_count_matches, tile_count_matches: map.tile_count_matches, mismatch: { missing: map.missing_from_dataset_count, extra: map.extra_in_dataset_count } } : null,
    quality, integrity,
    infrastructure: host ? { disk_free_gb: host.disk?.free_gb, backup_age_hours: host.backup_age_hours, backup_healthy: host.backup_healthy, runner_age_seconds: host.runner_age_seconds, runner_diagnostic_healthy: host.runner_healthy } : null,
    journal: journal.map(item => ({ kind: item.kind, title: item.title, status: item.status, at: item.at })),
  });
  const download = () => {
    const blob = new Blob([JSON.stringify(exportPayload(), null, 2)], { type: "application/json;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "bankrotai-reliability-report.json";
    document.body.appendChild(a);
    a.click();
    a.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1_000);
  };
  const copy = async () => {
    try { await navigator.clipboard.writeText(JSON.stringify(exportPayload(), null, 2)); }
    catch { setFailure("Не удалось скопировать отчёт. Используйте кнопку экспорта JSON."); }
  };
  const probe = async (source: ReliabilitySource) => {
    setAction(source.canonical_id);
    try { await probeSourceHealth(source.canonical_id); await load(); }
    catch { setFailure("Проверка источника не выполнена. Проверьте права доступа и настройки API."); }
    finally { setAction(""); }
  };

  return { action, backgroundJobs, configured, copy, count, degraded, download, expanded, failed, failure, filterTabs, filteredSources, geo, history, historyChecked, host, integrity, journal, journalFilter, load, loading, map, notChecked, paused, probe, problems, quality, qualityCounts, refreshing, role, sales, setExpanded, setJournalFilter, setShowAllProblems, setSortBy, setSourceFilter, setSourceQuery, showAllProblems, sortBy, sourceDonut, sourceFilter, sourceQuery, sources, sourceTime, stable, stableRatio, staleBlocks, statusTone, summary, systemTitle, validatedGeo, validatedPercent };
}

type ReliabilityModel = ReturnType<typeof useReliabilityModel>;

export function ReliabilityView(props: { refreshToken: number; role: string }) {
  const model = useReliabilityModel(props);
  const { configured, copy, count, degraded, download, failed, failure, load, loading, notChecked, paused, refreshing, sourceDonut, sources, sourceTime, stable, stableRatio, staleBlocks, summary } = model;
  return <section className="rel-dashboard" aria-label="Надёжность BankrotAI" aria-busy={loading}>
    <header className="rel-header">
      <div className="rel-heading"><ShieldCheck size={36} /><div><h1>Надёжность</h1><p>Состояние сбора, обработки и актуальности данных по всем источникам</p></div></div>
      <div className="rel-headerControls">
        <span className="rel-env"><Dot tone="ok" /> Production</span>
        <span className="rel-updated">Обновлено: <b>{moscow(summary?.generated_at)}</b><small>Источники: {moscow(sourceTime)}</small><small>Автообновление каждые 30 сек</small>
          {([["Сводка", summary?.generated_at], ["Источники", sourceTime]] as const).map(([label, at]) =>
            at && Date.now() - timestampEpoch(at) > 120_000
              ? <small key={label} className="rel-textWarn" role="status">{label} — данные старше 2 минут</small> : null)}{summary?.refresh_state && summary.refresh_state !== "fresh" && <small className="rel-textWarn" role="status">{summary.refresh_state === "error" ? "Показаны последние данные; обновление временно недоступно" : "Состояние обновляется в фоне"}</small>}{staleBlocks.length > 0 && <small className="rel-textWarn" role="status">Устарели: {staleBlocks.join(", ")}</small>}</span>
        <button className="rel-action" disabled={refreshing} onClick={() => void load()}><RefreshCcw size={16} className={refreshing ? "rel-spin" : ""} />{refreshing ? "Обновляем…" : "Обновить"}</button>
        <button className="rel-action" disabled={!summary} onClick={download}><Download size={16} />Экспорт отчёта</button>
      </div>
    </header>
    {failure && <div className="rel-warning" role="status"><AlertCircle size={16} />{failure}</div>}
    {loading && !summary && <div className="rel-loading" role="status"><span /><span /><span />Загружаем результаты проверки…</div>}
      <ReliabilityHero model={model} />
      <div className="rel-mainGrid">
        <section className="rel-card" id="rel-source-overview">
          <h2><Layers3 size={19} />Общая надёжность источников</h2>
          <div className="rel-chartRow">
            <div className="rel-donut" style={{ background: count ? sourceDonut : "#e4e8f0" }} aria-label={pct(count ? stableRatio : null) + " настроенных источников стабильны"}>
              <div><strong>{pct(count ? stableRatio : null)}</strong><span>работают без замечаний</span></div>
            </div>
            <div className="rel-legend">
              <div><Dot tone="ok" /><span>Работают стабильно</span><b>{n(stable)}</b></div>
              <div><Dot tone="warn" /><span>С ограничениями</span><b>{n(summary ? degraded : null)}</b></div>
              <div><Dot tone="bad" /><span>С ошибками</span><b>{n(summary ? failed : null)}</b></div>
              <div><Dot tone="neutral" /><span>Пауза / нет проверки</span><b>{n(summary ? paused + notChecked : null)}</b></div>
              <small>Настроено: {n(configured)} · всего в реестре: {n(loading && !sources.length ? null : sources.length)}. Исторические и пилотные источники не влияют на знаменатель.</small>
              {sources.some(s => !s.configured && s.overall_status === "failed") && (
                <small>Ошибки у источников вне расписания — {sources.filter(s => !s.configured && s.overall_status === "failed").map(s => s.canonical_id).join(", ")}.</small>
              )}
            </div>
          </div>
        </section>
        <AttentionList model={model} />
      </div>
      <SalesPanel snapshot={model.sales} sources={sources} />
      <SourcesTable model={model} />
      <div className="rel-bottomGrid">
        <GeoPanel model={model} />
        <DataQualityPanel model={model} />
        <InfrastructurePanel model={model} />
      </div>
      <MapDeliveryPanel model={model} />
      <ReliabilityJournal model={model} />
      <footer className="rel-footer"><span>Версия: {summary?.system.deployment_sha?.slice(0, 8) || "Неизвестно"} · Время всех проверок — Москва</span><button className="rel-action" disabled={!summary} onClick={() => void copy()}><Copy size={15} />Копировать отчёт</button></footer>
  </section>;
}

function ReliabilityHero({ model }: { model: ReliabilityModel }) {
  const { statusTone, summary, systemTitle } = model;
  return <div className="rel-hero">
        <div className={"rel-system rel-system--" + statusTone}>
          {statusTone === "ok" ? <ShieldCheck size={34} /> : statusTone === "bad" ? <ShieldAlert size={34} /> : <AlertTriangle size={34} />}
          <div><strong>{systemTitle}</strong><p>{summary?.system.reasons[0] || (statusTone === "ok" ? "По подтверждённым проверкам замечаний нет" : "Проверка ещё не завершена")}</p></div>
        </div>
        <ReliabilityKpis model={model} />
      </div>;
}

function ReliabilityKpis({ model }: { model: ReliabilityModel }) {
  const { configured, map, quality, stable, validatedGeo, validatedPercent } = model;
  return <div className="rel-heroStats">
          <StatCard icon={<Layers3 />} label="Источники" value={n(stable) + " / " + n(configured)} sub="в штатном режиме · настроенные" onClick={() => moveTo("rel-sources")} />
          <StatCard icon={<MapPin />} label="GEO" value={pct(validatedPercent)} sub={n(validatedGeo) + " с координатами"} onClick={() => moveTo("rel-geo")} />
          <StatCard icon={<MapIcon />} label="Карта" value={n(map?.point_count)} sub={map?.ok ? "публичная карта проверена" : "доставка требует проверки"} onClick={() => moveTo("rel-map")} />
          <StatCard icon={<Database />} label="Актуальные лоты" value={n(quality?.population)} sub="текущая рабочая выборка" onClick={() => moveTo("rel-quality")} />
        </div>;
}

function AttentionList({ model }: { model: ReliabilityModel }) {
  const { problems, setShowAllProblems, showAllProblems, sources, setSourceFilter, setSourceQuery, setExpanded } = model;
  const openProblem = (id: string) => {
    if (sources.some(source => source.canonical_id === id)) {
      setSourceFilter("all"); setSourceQuery("");
      setExpanded(previous => previous.includes(id) ? previous : [...previous, id]);
      window.requestAnimationFrame(() => {
        const row = document.getElementById("rel-source-" + id);
        row?.scrollIntoView?.({ behavior: "smooth", block: "center" }); row?.focus();
      });
    } else moveTo(id === "backup" || id === "runner" ? "rel-infra" : id === "invariants" ? "rel-quality" : "rel-map");
  };
  return <section className="rel-card" id="rel-attention">
          <div className="rel-cardTitle"><h2><AlertTriangle size={19} />Актуальные проблемы <em>({n(model.loading && !problems.length ? null : problems.length)})</em></h2><button className="rel-link" onClick={() => setShowAllProblems(v => !v)}>{showAllProblems ? "Свернуть" : "Все проблемы"}</button></div>
          <div className="rel-issues">
            {(showAllProblems ? problems : problems.slice(0, 5)).map(p => <button type="button" className="rel-issue" key={p.id} onClick={() => openProblem(p.id)}>
              <span className="rel-issueName">{p.name}</span><span title={p.message} className="rel-issueMessage">{p.message}</span>
              <span className="rel-issueDate" title={moscow(p.at)}>{age(p.at)}</span>
              <span className={"rel-pill rel-pill--" + p.severity}>{p.severity === "bad" ? "Высокий" : "Средний"}</span>
            </button>)}
            {!problems.length && <p className="rel-empty">{model.loading ? "Проверка проблем ещё не завершена." : !model.summary && !sources.length ? "Результаты проверки пока не получены." : "Актуальных проблем по доступным проверкам не обнаружено."}</p>}
          </div>
        </section>;
}

function SourcesTable({ model }: { model: ReliabilityModel }) {
  const { action, backgroundJobs, expanded, filterTabs, filteredSources, host, probe, role, setExpanded, setSortBy, setSourceFilter, setSourceQuery, sortBy, sourceFilter, sourceQuery, sources } = model;
  return <section className="rel-card" id="rel-sources">
        <div className="rel-cardTitle"><h2><Layers3 size={19} />Источники данных <span>({n(model.loading && !sources.length ? null : sources.length)})</span></h2><small>Настроенные, подключённые и исторические · строка на один источник</small></div>
        <div className="rel-toolbar">
          <div className="rel-tabs" role="group" aria-label="Фильтр источников">
            {filterTabs.map(([key, title, value]) => <button key={key} type="button" aria-pressed={sourceFilter === key} className={"rel-tab rel-tab--" + key + (sourceFilter === key ? " is-active" : "")} onClick={() => setSourceFilter(key)}>{title} <b>{n(model.loading && !sources.length ? null : value)}</b></button>)}
          </div>
          <label className="rel-search"><Search size={17} /><input aria-label="Поиск по источнику" placeholder="Поиск по источнику…" value={sourceQuery} onChange={e => setSourceQuery(e.target.value)} /></label>
          <label className="rel-sort"><span className="srOnly">Сортировка источников</span><select value={sortBy} onChange={e => setSortBy(e.target.value)}><option value="severity">Сначала с проблемами</option><option value="latest">По последнему проходу</option><option value="name">По названию</option></select></label>
        </div>
        <div className="rel-tableScroll"><div className="rel-table" role="table" aria-label="Состояние источников">
          <div role="row" className="rel-tableHead"><span>Источник</span><span>Статус</span><span>Актуальность</span><span>Полный снимок</span><span>За проход</span><span>Последний проход</span><span>Изменения</span><span>Текущая проблема</span><span /></div>
          {filteredSources.map(source => {
            const open = expanded.includes(source.canonical_id);
            const tone = source.overall_status === "healthy" ? "ok" : source.overall_status === "failed" ? "bad" : source.overall_status === "degraded" ? "warn" : "neutral";
            const message = sourceProblemMessage(source) || "—";
            const stageEvidence = source.readiness_stage ? source.readiness_evidence?.[source.readiness_stage] : undefined;
            return <React.Fragment key={source.canonical_id}>
              <button type="button" id={"rel-source-" + source.canonical_id} className="rel-tableRow" role="row" aria-expanded={open} onClick={() => setExpanded(prev => open ? prev.filter(id => id !== source.canonical_id) : [...prev, source.canonical_id])}>
                <span className="rel-sourceName"><i aria-hidden="true">{source.display_name_ru.slice(0, 1).toUpperCase()}</i><strong>{source.display_name_ru}</strong><small>{source.canonical_id}</small>{source.readiness_stage && <small className="rel-readiness" title={source.readiness_reason || undefined}>{source.readiness_stage_ru || "Стадия не подтверждена"}</small>}</span>
                <span><span className={"rel-pill rel-pill--" + tone}><Dot tone={tone} />{statusLabel(source.overall_status)}</span>
                  {!source.paused && source.last_attempt_status === "running" && <small>Идёт обход</small>}
                </span>
                <span><span className={"rel-pill rel-pill--" + (source.freshness_status === "fresh" ? "ok" : source.freshness_status === "stale" || source.freshness_status === "failed" ? "bad" : "warn")}>{statusLabel(source.freshness_status)}</span></span>
                <span><span className={"rel-pill rel-pill--" + (source.coverage_status === "fresh" || source.acceptance_catalogue_fresh ? "ok" : "warn")}>{source.acceptance_catalogue_fresh ? (source.canonical_id === "torgi-russia.ru" ? "Недвижимость: обход пройден" : source.canonical_id === "alfalot.ru" ? "Каталог продаж: пройден" : "Приём заявок: пройден") : statusLabel(source.coverage_status)}</span></span>
                <span className="rel-mono">{n(source.items_seen)}</span>
                <span title={moscow(source.last_attempt_at)}>{age(source.last_attempt_at)}</span>
                <span className="rel-mono">+{n(source.last_items_inserted)} / Δ{n(source.last_items_updated)}</span>
                <span className="rel-ellipsis" title={message}>{message}</span><ChevronDown className={open ? "rel-flip" : ""} size={17} />
              </button>
              {open && <div className="rel-rowDetails">
                {source.readiness_stage && <div><b>Стадия готовности</b><span>{source.readiness_stage_ru || "Не подтверждена"}</span></div>}
                <div><b>Последняя успешная загрузка</b><span>{moscow(source.last_success_at)}</span></div>
                <div><b>Последняя успешная проверка доступа</b><span>{moscow(source.last_probe_success_at)}</span></div>
                <div><b>Последний полный снимок</b><span>{moscow(source.last_full_snapshot_at || source.last_complete_success_at)}</span></div>
                {source.acceptance_catalogue_at && <div><b>{source.canonical_id === "alfalot.ru" ? "Полный каталог продаж GD (без архивирования)" : "Полный каталог приёма заявок (без архивирования)"}</b><span>{moscow(source.acceptance_catalogue_at)}</span></div>}
                <div><b>Последняя попытка</b><span>{source.snapshot_completeness_status === "acceptance_complete" && source.canonical_id === "torgi-russia.ru" ? "Недвижимость: обход пройден" : source.snapshot_completeness_status === "acceptance_complete" && source.canonical_id === "alfalot.ru" ? "Каталог продаж: пройден" : statusLabel(source.snapshot_completeness_status || source.last_attempt_status)}</span></div>
                <div><b>Повтор</b><span>{source.retry_overdue ? "Просрочен: " : ""}{moscow(source.next_retry_at)}</span></div>
                <div><b>Соединение</b><span>{statusLabel(source.circuit_state)}</span></div>
                <div><b>Добавлено / обновлено / архивировано</b><span>{n(source.last_items_inserted)} / {n(source.last_items_updated)} / {n(source.last_items_archived)}</span></div>
                <div><b>Исторические имена</b><span>{source.aliases.length ? source.aliases.join(", ") : "Нет"}</span></div>
                {source.readiness_reason && <div className="rel-rowDetailsWide"><b>Причина текущей стадии</b><span>{source.readiness_reason}</span></div>}
                {source.readiness_next_action && <div className="rel-rowDetailsWide"><b>Следующий рекомендуемый шаг</b><span>{source.readiness_next_action}</span></div>}
                {stageEvidence?.evidence && <div className="rel-rowDetailsWide"><b>Подтверждение стадии</b><span>{stageEvidence.evidence}{stageEvidence.verified_at ? " · " + moscow(stageEvidence.verified_at) : ""}{stageEvidence.verified_sha ? " · SHA " + stageEvidence.verified_sha : ""}</span></div>}
                {source.last_gate_block_category && <div><b>Последняя блокировка</b><span>{statusLabel(source.last_gate_block_category)} · {moscow(source.last_gate_block_at)}</span></div>}
                
                {source.current_error && <p>Техническая ошибка: {source.current_error}</p>}
                {source.last_historical_error && <p>Историческая ошибка: {source.last_historical_error.slice(0, 300)}</p>}
                {role === "admin" && backgroundJobs && !host?.read_only && source.registered && <button className="rel-action" disabled={Boolean(action)} onClick={() => void probe(source)}><RefreshCcw size={14} />Проверить источник</button>}
              </div>}
            </React.Fragment>;
          })}
          {!filteredSources.length && <p className="rel-empty">{model.loading && !sources.length ? "Результаты проверки источников ещё загружаются." : "Источники по заданным условиям не найдены."}</p>}
        </div></div>
        <p className="rel-footnote">«За проход» — число просмотренных записей последней синхронизации, не объём базы. Текущая ошибка не включает сбои, закрытые более поздним успешным проходом.</p>
      </section>;
}

function GeoPanel({ model }: { model: ReliabilityModel }) {
  const { geo, validatedGeo, validatedPercent } = model;
  return <section className="rel-card" id="rel-geo">
          <h2><MapPin size={19} />GEO · координаты</h2>
          <div className="rel-geoNumbers"><div><strong>{n(validatedGeo)}</strong><small>с текущими координатами</small></div><div><strong>{pct(validatedPercent)}</strong><small>покрытие выборки</small></div></div>
          <div className="rel-progress" role="progressbar" aria-label="Покрытие GEO" aria-valuenow={validatedPercent ?? 0} aria-valuemin={0} aria-valuemax={100}><span style={{ width: String(Math.min(100, Math.max(0, validatedPercent || 0))) + "%" }} /></div>
          {geo?.input_raw_db_points !== undefined && !!geo.input_precision_review && <p className="rel-footnote">Точек в БД: {n(geo.input_raw_db_points)}. Требуют проверки точности: {n(geo.input_precision_review)}.</p>}
          <p className="rel-footnote" title={geo?.scope_description_ru}>Объектов в текущей GEO-выборке: {n(geo?.total)}. {geo?.scope_description_ru}</p>
          <div className="rel-kv"><div><Dot tone="warn" />Требуют обработки <b>{n(geo?.actionable_remaining)}</b></div><div><Dot tone="warn" />Соответствие не найдено <b>{n(geo?.deferred_no_match)}</b></div><div><Dot tone="bad" />Не прошло проверку <b>{n(geo?.deferred_validation)}</b></div><div><Dot tone="neutral" />Ожидание сети <b>{n(geo?.network_wait)}</b></div><div><Dot tone="neutral" />Отложено очередью <b>{n(geo?.p7_held)}</b></div><div><Dot tone="neutral" />Недостаточно данных <b>{n(geo?.deferred_bad_input)}</b></div></div>
        </section>;
}

function DataQualityPanel({ model }: { model: ReliabilityModel }) {
  const { history, historyChecked, quality, qualityCounts } = model;
  const fields = quality?.fields;
  return <section className="rel-card" id="rel-quality">
          <h2><Database size={19} />Полнота и качество данных</h2>
          <div className="rel-qualityIntro"><span>Актуальных публикаций</span><strong>{n(quality?.population)}</strong></div>
          <TradeFormQuality snapshot={quality?.trade_forms} />
          {quality?.publication_fields && <details>
            <summary>Требуют проверки среди активных публикаций без двух приостановленных источников · цена {n(quality.publication_fields.filter(r => r.open && r.field === "price").reduce((a,r) => a+r.count,0))} · дата торгов {n(quality.publication_fields.filter(r => r.open && r.field === "date").reduce((a,r) => a+r.count,0))}</summary>
            <div>{quality.publication_fields.map(r => <details key={r.source+r.field+(r.reason_code ?? r.reason)}>
              <summary><Dot tone={r.open ? "warn" : "neutral"} />{r.source} · {r.field === "price" ? "Цена" : "Дата"} · {r.reason} <b>{n(r.count)}</b></summary>
              <PublicationFieldPages group={r} snapshotAt={quality.publication_fields_snapshot_at} />
            </details>)}</div>
          </details>}
          {fields ? <>
            <div className="rel-qualityIntro"><span>Общая полнота применимых полей</span><strong>{pct(quality?.completeness_percent)}</strong></div>
            <div className="rel-kv">{Object.entries(fields).map(([key, item]) => <div key={key}><Dot tone={item.invalid || item.partial_invalid || item.applicable_missing ? "warn" : "neutral"} />{item.label_ru}<b>{n(item.present)} / {n(item.applicable_fields)} <small>полнота {pct(item.completeness_percent)} · дефектность {pct(item.defect_percent)}</small></b></div>)}</div>
            <div className="rel-kv">
              <div>Отсутствуют обязательные значения <b>{n(quality?.totals?.applicable_missing)}</b></div>
              <div>Некорректные поля <b>{n(quality?.totals?.invalid)}</b></div>
              <div>Некорректные значения <b>{n(quality?.totals?.invalid_values)}</b></div>
              <div>Частично некорректные поля <b>{n(quality?.totals?.partial_invalid)}</b></div>
              <div>Неприменимые поля <b>{n(quality?.totals?.not_applicable)}</b></div>
              <div>Неизвестная применимость <b>{n(quality?.totals?.unknown_applicability)}</b></div>
              <div>Доля дефектных полей <b>{pct(quality?.defect_percent)}</b></div>
            </div>
            <p className="rel-footnote">{quality.policy_description_ru}</p>
          </> : <div className="rel-kv">{qualityItems.map(([key, label, tone]) => <div key={key}><Dot tone={tone} />{label}<b>{n(qualityCounts[key])} <small>{quality?.percentages?.[key] == null ? "—" : pct(quality.percentages[key])}</small></b></div>)}</div>}
          <details className="rel-history"><summary>Историческая база <ChevronDown size={15} /></summary>{historyChecked && history ? <div className="rel-kv"><div>Всего записей <b>{n(history.total_lots)}</b></div><div>Активные по статусу (история) <b>{n(history.active_lots)}</b></div><div>Архивные <b>{n(history.archived_lots)}</b></div><div>Дубликаты <b>{n(history.duplicate_lots)}</b></div><div>Исторические GEO-снимки <b>{n(history.geocoded_lots)}</b></div></div> : <p>Историческая проверка недоступна</p>}</details>
          <p className="rel-footnote">Проценты рассчитаны только от текущей рабочей выборки. Историческая база не влияет на этот знаменатель.</p>
        </section>;
}

function InfrastructurePanel({ model }: { model: ReliabilityModel }) {
  const { configured, degraded, failed, host, stable, paused, notChecked } = model;
  const sourcesTone = configured && stable === configured ? "rel-textOk"
    : failed || degraded || (stable ?? 0) > 0 ? "rel-textWarn" : "rel-textNeutral";
  return <section className="rel-card" id="rel-infra">
          <h2><Server size={19} />Инфраструктура</h2>
          <div className="rel-infra">
            <div><HardDrive size={18} /><span>Свободно на диске</span><b className={host?.disk?.status === "unknown" || host?.disk?.free_gb == null ? "rel-textNeutral" : host.disk.free_gb < 15 ? "rel-textBad" : host.disk.free_gb < 25 ? "rel-textWarn" : "rel-textOk"}>{host?.disk?.free_gb == null ? "Нет данных" : host.disk.free_gb.toLocaleString("ru-RU", { maximumFractionDigits: 1 }) + " ГБ"}<small>Норма от 25 ГБ · критично ниже 15 ГБ</small></b></div>
            <div><CheckCircle2 size={18} /><span>Резервная копия</span><b className={host?.backup_healthy ? "rel-textOk" : "rel-textWarn"}>{host?.backup_healthy ? "Восстановление проверено" : "Требует проверки"}<small>{host?.backup_age_hours == null ? "Возраст неизвестен" : host.backup_age_hours.toLocaleString("ru-RU", { maximumFractionDigits: 1 }) + " ч назад"} · {host?.backup?.size_bytes == null ? "Размер неизвестен" : n(Math.round(host.backup.size_bytes / 1048576)) + " МБ"}</small></b></div>
            <div><Clock3 size={18} /><span>Диагностика Runner</span><b className={host?.runner_healthy ? "rel-textOk" : "rel-textWarn"}>{host?.runner_healthy ? "Свежая проверка" : "Нет свежей проверки"}<small>{host?.runner_age_seconds == null ? "Возраст неизвестен" : n(Math.round(host.runner_age_seconds / 60)) + " мин назад"} · проверка: {moscow(host?.runner_diagnostic?.checked_at)} · не статус процесса</small></b></div>
            <div><Server size={18} /><span>API / база</span><b className={host?.api?.status === "ok" && host?.database?.status === "ok" ? "rel-textOk" : "rel-textWarn"}>{host?.api?.status === "ok" && host?.database?.status === "ok" ? "Доступны" : "Проверка недоступна"}<small>Текущий запрос к базе</small></b></div>
            <div><Clock3 size={18} /><span>Очередь задач</span><b className="rel-textNeutral">{host?.queue?.status === "disabled" ? "Отключена по конфигурации" : "Не проверена"}<small>{host?.read_only ? "Режим только для чтения" : "Статус процесса не подтверждён"}</small></b></div>
            <div><Layers3 size={18} /><span>Источники</span><b className={sourcesTone}>{n(stable)} из {n(configured)} без замечаний<small>На паузе: {n(paused)} · нет проверки: {n(notChecked)}</small></b></div>
          </div>
          <button className="rel-link" onClick={() => moveTo("rel-map")}>Детальная проверка доставки карты</button>
        </section>;
}

function MapDeliveryPanel({ model }: { model: ReliabilityModel }) {
  const { integrity, map } = model;
  const failed = map?.delivery_status === "failed";
  const manifestNotApplicable = map?.delivery_mode === "database_api";
  return <section className="rel-card" id="rel-map">
        <div className="rel-cardTitle"><h2><MapIcon size={19} />Карта: доставка и целостность</h2><span className={"rel-pill rel-pill--" + (map?.ok ? "ok" : failed ? "bad" : "warn")}>{map?.ok ? "Проверена" : failed ? "Ошибка доставки" : "Не подтверждена"}</span></div>
        {integrity?.checked === false && <p className="rel-footnote" role="status">{integrity.status === "error" ? "Сверка временно недоступна. Повтор запланирован автоматически." : integrity.status === "stale" ? "Показаны прошлые результаты. Сверка обновляется." : "Сверка выполняется в фоне. Результаты пока не подтверждены."}</p>}
        <div className="rel-delivery">
          {[
            ["База данных", integrity?.current_dataset_count === 1, "Текущих наборов: " + n(integrity?.current_dataset_count)],
            ["Набор карты", map?.dataset_status === "ready" && map?.point_count_matches === true && map?.tile_count_matches === true, "Версия: " + (map?.dataset_version || "нет")],
            ["Публичный манифест", manifestNotApplicable || (map?.public_manifest?.checked && map?.public_manifest?.ok === true), manifestNotApplicable ? "Не используется: карта выдаётся через API" : map?.public_manifest?.checked ? map.public_manifest.ok === true ? "Сверены версия и размеры" : "Проверка выявила ошибку" : "Проверка ожидается"],
            ["Согласованность", map?.ok, "Отсутствуют: " + n(map?.missing_from_dataset_count) + " · лишние: " + n(map?.extra_in_dataset_count)],
          ].map(([name, checked, detail]) => <div key={String(name)}><span>{checked ? <CheckCircle2 size={19} className="rel-textOk" /> : <XCircle size={19} className="rel-textWarn" />}</span><b>{name}</b><small>{detail}</small></div>)}
        </div>
        <p className="rel-footnote">Опубликовано: {moscow(map?.published_at)} · Сверка базы: {moscow(map?.checked_at)} · После публикации ожидают следующей сборки: {n(map?.pending_missing_count)} новых и {n(map?.pending_extra_count)} исключаемых объектов. Проверка манифеста кешируется 5 минут.</p>
      </section>;
}

function ReliabilityJournal({ model }: { model: ReliabilityModel }) {
  const { journal, journalFilter, setJournalFilter } = model;
  return <section className="rel-card" id="rel-journal">
        <div className="rel-cardTitle"><h2><Clock3 size={19} />Журнал операций</h2><div className="rel-tabs" role="group" aria-label="Фильтр журнала">{([["all", "Все"], ["errors", "Ошибки"], ["sources", "Источники"], ["geo", "GEO"]] as Array<[JournalFilter, string]>).map(([key, value]) => <button key={key} className={"rel-tab" + (journalFilter === key ? " is-active" : "")} aria-pressed={journalFilter === key} onClick={() => setJournalFilter(key)}>{value}</button>)}</div></div>
        <div className="rel-journal">{journal.slice(0, 60).map((item, i) => <div key={item.kind + String(i)}><span className={"rel-pill rel-pill--" + (item.status === "failed" ? "bad" : item.status === "success" || item.status === "completed" ? "ok" : "warn")}>{statusLabel(item.status)}</span><strong>{item.title}</strong><span>{item.detail}</span><small>{moscow(item.at)}</small></div>)}{!journal.length && <p className="rel-empty">Событий для выбранного фильтра нет.</p>}</div>
      </section>;
}
