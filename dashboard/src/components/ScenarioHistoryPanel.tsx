import { useEffect, useState } from "react";
import {
  Activity,
  Database,
  History,
  Pause,
  Play,
  RefreshCw,
  SkipBack,
  SkipForward,
  Upload,
} from "lucide-react";
import type {
  AuditDiagnostics,
  ButlerEvent,
  CommandResultFeedback,
  OrderAuditRecord,
  ScenarioRunRecord,
} from "../types";

interface ScenarioHistoryPanelProps {
  scenarios: ScenarioRunRecord[];
  auditOrders: OrderAuditRecord[];
  diagnostics: AuditDiagnostics | null;
  readOnlyLocked: boolean;
  onRefresh: () => Promise<void>;
  onRecordScenarioReport: (
    payload: Record<string, unknown>
  ) => Promise<CommandResultFeedback>;
}

function fmtTs(epochSec: number | null | undefined): string {
  if (typeof epochSec !== "number" || !Number.isFinite(epochSec) || epochSec <= 0) {
    return "N/A";
  }
  return new Date(epochSec * 1000).toLocaleTimeString([], {
    hour12: false,
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function fmtSec(val: number | null | undefined): string {
  return typeof val === "number" && Number.isFinite(val) ? `${val.toFixed(2)}s` : "N/A";
}

export function ScenarioHistoryPanel({
  scenarios,
  auditOrders,
  diagnostics,
  readOnlyLocked,
  onRefresh,
  onRecordScenarioReport,
}: ScenarioHistoryPanelProps) {
  const [selectedScenarioId, setSelectedScenarioId] = useState<number | null>(null);
  const [selectedOrderId, setSelectedOrderId] = useState<string | null>(null);
  const [replayIndex, setReplayIndex] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [importFeedback, setImportFeedback] = useState<CommandResultFeedback | null>(null);

  const activeScenario =
    scenarios.find((s) => s.id === selectedScenarioId) ?? scenarios[0] ?? null;

  const activeOrder =
    auditOrders.find((o) => o.order_id === selectedOrderId) ?? auditOrders[0] ?? null;

  const replayEvents: ButlerEvent[] = activeScenario ? activeScenario.events : [];
  const clampedReplayIdx =
    replayEvents.length > 0 ? Math.min(replayIndex, replayEvents.length - 1) : 0;
  const currentReplayEvent =
    replayEvents.length > 0 ? replayEvents[clampedReplayIdx] : null;

  useEffect(() => {
    setReplayIndex(0);
    setPlaying(false);
  }, [activeScenario?.id]);

  useEffect(() => {
    if (!playing || replayEvents.length === 0) return;
    const timer = window.setInterval(() => {
      setReplayIndex((prev) => {
        if (prev + 1 >= replayEvents.length) {
          setPlaying(false);
          return prev;
        }
        return prev + 1;
      });
    }, 850);
    return () => window.clearInterval(timer);
  }, [playing, replayEvents.length]);

  const handleJsonUpload = async (file: File | null) => {
    if (!file) return;
    try {
      const text = await file.text();
      const parsed = JSON.parse(text) as Record<string, unknown>;
      const fb = await onRecordScenarioReport(parsed);
      setImportFeedback(fb);
    } catch (err) {
      setImportFeedback({
        ok: false,
        statusCode: 400,
        message: `Invalid scenario JSON file: ${err instanceof Error ? err.message : "parse error"}`,
        timestamp: Date.now(),
      });
    }
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 20 }}>
      {/* SCENARIO RUN HISTORY & OBSERVED EVENT REPLAY */}
      <div className="grid-2">
        <section className="card">
          <div className="card-header">
            <div className="card-title-group">
              <History size={17} color="#C2593F" />
              <h2 className="card-title">Scenario Verification History</h2>
              <span className="card-tag">SQLite Persisted ({scenarios.length})</span>
            </div>
            <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
              <button
                type="button"
                className="btn"
                style={{ padding: "5px 10px", fontSize: 12 }}
                onClick={() => void onRefresh()}
              >
                <RefreshCw size={13} /> Refresh
              </button>
              <label
                className={`btn ${readOnlyLocked ? "" : "btn-gold"}`}
                style={{
                  padding: "5px 10px",
                  fontSize: 12,
                  opacity: readOnlyLocked ? 0.55 : 1,
                  pointerEvents: readOnlyLocked ? "none" : "auto",
                }}
              >
                <Upload size={13} /> Import Runner JSON
                <input
                  type="file"
                  accept="application/json,.json"
                  disabled={readOnlyLocked}
                  style={{ display: "none" }}
                  onChange={(e) => void handleJsonUpload(e.target.files?.[0] ?? null)}
                />
              </label>
            </div>
          </div>

          {importFeedback && (
            <div
              className={`alert ${importFeedback.ok ? "alert-sage" : "alert-crimson"}`}
              style={{ marginBottom: 12 }}
            >
              <span className="mono">{importFeedback.message}</span>
            </div>
          )}

          {scenarios.length === 0 ? (
            <div className="kv-unavailable">
              No scenario runs recorded in SQLite yet. Run{" "}
              <span className="mono">scenario_runner --json-out ...</span> and POST to{" "}
              <span className="mono">/api/scenarios/record</span> (or import above).
            </div>
          ) : (
            <div className="timeline-list">
              {scenarios.map((run) => {
                const isSelected = activeScenario?.id === run.id;
                return (
                  <button
                    key={run.id}
                    type="button"
                    onClick={() => setSelectedScenarioId(run.id)}
                    className="timeline-row"
                    style={{
                      textAlign: "left",
                      cursor: "pointer",
                      borderColor: isSelected ? "#C2593F" : "#E4DDD3",
                      backgroundColor: isSelected ? "#FBF0ED" : "#FFFFFF",
                    }}
                  >
                    <div
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        alignItems: "center",
                        gap: 8,
                        flexWrap: "wrap",
                      }}
                    >
                      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                        <span className={`pill ${run.passed ? "pill-sage" : "pill-crimson"} mono`}>
                          {run.passed ? "PASS" : "FAIL"}
                        </span>
                        <span className="mono" style={{ fontWeight: 700, fontSize: 13 }}>
                          Scenario {run.variant}
                        </span>
                        <span className="mono" style={{ fontSize: 11.5, color: "#5C5149" }}>
                          {fmtSec(run.duration_sec)} · {run.events.length} observed events
                        </span>
                      </div>
                      <span className="mono" style={{ fontSize: 11.5, color: "#84776D" }}>
                        {fmtTs(run.started_at)} → {fmtTs(run.ended_at)}
                      </span>
                    </div>
                    <div style={{ fontSize: 12.5, color: "#5C5149", marginTop: 6 }}>
                      {run.details || run.failure_reason || "No details"}
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </section>

        {/* OBSERVED EVENT REPLAY INSPECTOR */}
        <section className="card card-linen">
          <div className="card-header">
            <div className="card-title-group">
              <Play size={16} color="#3F6E58" />
              <h2 className="card-title">Observed Event Replay Inspector</h2>
              <span className="card-tag">Strictly Observed Only</span>
            </div>
            {activeScenario && (
              <span className="pill pill-terracotta mono">Variant {activeScenario.variant}</span>
            )}
          </div>

          {!activeScenario ? (
            <div className="kv-unavailable">
              Select a recorded scenario run to inspect and step through its observed event stream.
            </div>
          ) : (
            <>
              <div className="kv-grid" style={{ marginBottom: 12 }}>
                <div className="kv-box">
                  <div className="kv-label">Outcome / Duration</div>
                  <div className="kv-value mono">
                    {activeScenario.passed ? "PASS" : "FAIL"} · {fmtSec(activeScenario.duration_sec)}
                  </div>
                </div>
                <div className="kv-box">
                  <div className="kv-label">Order IDs</div>
                  <div className="kv-value mono" style={{ fontSize: 12.5 }}>
                    {activeScenario.order_ids.length > 0
                      ? activeScenario.order_ids.join(", ")
                      : "N/A"}
                  </div>
                </div>
              </div>

              {activeScenario.failure_reason && (
                <div className="alert alert-crimson" style={{ marginBottom: 12 }}>
                  <span className="mono">Failure Reason: {activeScenario.failure_reason}</span>
                </div>
              )}

              {replayEvents.length === 0 ? (
                <div className="kv-unavailable">
                  0 observed events captured for this scenario run (never reconstructed synthetically).
                </div>
              ) : (
                <>
                  <div
                    style={{
                      display: "flex",
                      alignItems: "center",
                      gap: 8,
                      flexWrap: "wrap",
                      marginBottom: 10,
                    }}
                  >
                    <button
                      type="button"
                      className="btn"
                      style={{ padding: "5px 9px" }}
                      onClick={() => {
                        setPlaying(false);
                        setReplayIndex((i) => Math.max(0, i - 1));
                      }}
                    >
                      <SkipBack size={13} />
                    </button>
                    <button
                      type="button"
                      className="btn btn-primary"
                      style={{ padding: "5px 12px" }}
                      onClick={() => {
                        if (!playing && clampedReplayIdx >= replayEvents.length - 1) {
                          setReplayIndex(0);
                        }
                        setPlaying((p) => !p);
                      }}
                    >
                      {playing ? <Pause size={13} /> : <Play size={13} />}
                      {playing ? "Pause" : "Replay"}
                    </button>
                    <button
                      type="button"
                      className="btn"
                      style={{ padding: "5px 9px" }}
                      onClick={() => {
                        setPlaying(false);
                        setReplayIndex((i) => Math.min(replayEvents.length - 1, i + 1));
                      }}
                    >
                      <SkipForward size={13} />
                    </button>
                    <input
                      type="range"
                      min={0}
                      max={Math.max(0, replayEvents.length - 1)}
                      value={clampedReplayIdx}
                      onChange={(e) => {
                        setPlaying(false);
                        setReplayIndex(Number(e.target.value));
                      }}
                      style={{ flex: 1, minWidth: 120 }}
                    />
                    <span className="mono" style={{ fontSize: 12 }}>
                      {clampedReplayIdx + 1}/{replayEvents.length}
                    </span>
                  </div>

                  {currentReplayEvent && (
                    <div className="kv-box" style={{ marginBottom: 12 }}>
                      <div
                        style={{
                          display: "flex",
                          justifyContent: "space-between",
                          gap: 8,
                          flexWrap: "wrap",
                          marginBottom: 6,
                        }}
                      >
                        <span className="pill pill-terracotta mono">
                          {currentReplayEvent.event_type}
                        </span>
                        <span className="mono" style={{ fontSize: 11.5, color: "#5C5149" }}>
                          {fmtTs(currentReplayEvent.timestamp)} · state={currentReplayEvent.state}
                          {currentReplayEvent.target ? ` · target=${currentReplayEvent.target}` : ""}
                        </span>
                      </div>
                      <pre
                        className="mono"
                        style={{ margin: 0, fontSize: 11.5, overflowX: "auto", color: "#5C5149" }}
                      >
                        {JSON.stringify(currentReplayEvent.details, null, 2)}
                      </pre>
                    </div>
                  )}

                  <div className="timeline-list" style={{ maxHeight: 220 }}>
                    {replayEvents.map((ev, idx) => (
                      <button
                        key={`${ev.timestamp}-${ev.event_type}-${idx}`}
                        type="button"
                        className="timeline-row"
                        onClick={() => {
                          setPlaying(false);
                          setReplayIndex(idx);
                        }}
                        style={{
                          textAlign: "left",
                          cursor: "pointer",
                          padding: "7px 10px",
                          borderColor: idx === clampedReplayIdx ? "#C2593F" : "#E4DDD3",
                          backgroundColor: idx === clampedReplayIdx ? "#FBF0ED" : "#FFFFFF",
                        }}
                      >
                        <div style={{ display: "flex", justifyContent: "space-between", gap: 8 }}>
                          <span className="mono" style={{ fontSize: 12, fontWeight: 600 }}>
                            {idx + 1}. {ev.event_type}
                            {ev.target ? ` (${ev.target})` : ""}
                          </span>
                          <span className="mono" style={{ fontSize: 11.5, color: "#84776D" }}>
                            {ev.state} · {fmtTs(ev.timestamp)}
                          </span>
                        </div>
                      </button>
                    ))}
                  </div>
                </>
              )}
            </>
          )}
        </section>
      </div>

      {/* AUDITED ORDERS LIFECYCLE & SQLITE DIAGNOSTICS */}
      <div className="grid-2">
        <section className="card">
          <div className="card-header">
            <div className="card-title-group">
              <Activity size={17} color="#B0893E" />
              <h2 className="card-title">Audited Order Phase Breakdown</h2>
              <span className="card-tag">Per-Order Milestones ({auditOrders.length})</span>
            </div>
          </div>

          {auditOrders.length === 0 ? (
            <div className="kv-unavailable">No orders persisted in SQLite audit store yet.</div>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                {auditOrders.slice(0, 12).map((ord) => (
                  <button
                    key={ord.order_id}
                    type="button"
                    className={`btn mono ${
                      activeOrder?.order_id === ord.order_id ? "btn-primary" : ""
                    }`}
                    style={{ padding: "4px 10px", fontSize: 12 }}
                    onClick={() => setSelectedOrderId(ord.order_id)}
                  >
                    {ord.order_id} ({ord.status})
                  </button>
                ))}
              </div>

              {activeOrder && (
                <>
                  <div className="kv-grid">
                    <div className="kv-box">
                      <div className="kv-label">Kitchen Nav / Wait</div>
                      <div className="kv-value mono">
                        {fmtSec(activeOrder.phase_durations_sec.kitchen_nav)} /{" "}
                        {fmtSec(activeOrder.phase_durations_sec.kitchen_wait)}
                      </div>
                    </div>
                    <div className="kv-box">
                      <div className="kv-label">Return Nav</div>
                      <div className="kv-value mono">
                        {fmtSec(activeOrder.phase_durations_sec.return_nav)}
                      </div>
                    </div>
                    <div className="kv-box">
                      <div className="kv-label">Total Duration</div>
                      <div className="kv-value mono">
                        {fmtSec(activeOrder.phase_durations_sec.total_duration)}
                      </div>
                    </div>
                    <div className="kv-box">
                      <div className="kv-label">Disposition / Return</div>
                      <div className="kv-value mono" style={{ fontSize: 12.5 }}>
                        {activeOrder.food_recovery_disposition ?? "N/A"} /{" "}
                        {activeOrder.return_destination ?? "N/A"}
                      </div>
                    </div>
                  </div>

                  {Object.keys(activeOrder.phase_durations_sec.table_phases).length > 0 && (
                    <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                      {Object.entries(activeOrder.phase_durations_sec.table_phases).map(
                        ([tbl, p]) => (
                          <span key={tbl} className="pill pill-muted mono">
                            {tbl}: nav={fmtSec(p.nav_sec)} · wait={fmtSec(p.wait_sec)}
                          </span>
                        )
                      )}
                    </div>
                  )}
                </>
              )}
            </div>
          )}
        </section>

        <section className="card">
          <div className="card-header">
            <div className="card-title-group">
              <Database size={17} color="#3F6E58" />
              <h2 className="card-title">SQLite Persistence &amp; Diagnostics</h2>
              <span className="card-tag">Async Writer</span>
            </div>
            <span
              className={`pill ${
                diagnostics?.persistence.db_ready && diagnostics?.persistence.writer_alive
                  ? "pill-sage"
                  : "pill-gold"
              }`}
            >
              {diagnostics?.persistence.db_ready ? "DB Ready" : "Check Persistence"}
            </span>
          </div>

          {!diagnostics ? (
            <div className="kv-unavailable">Diagnostics unavailable.</div>
          ) : (
            <>
              <div className="kv-grid" style={{ marginBottom: 12 }}>
                <div className="kv-box">
                  <div className="kv-label">Persisted Events / Orders</div>
                  <div className="kv-value mono">
                    {diagnostics.persistence.total_persisted_events} /{" "}
                    {diagnostics.persistence.total_persisted_orders}
                  </div>
                </div>
                <div className="kv-box">
                  <div className="kv-label">Scenario Runs Stored</div>
                  <div className="kv-value mono">
                    {diagnostics.persistence.total_scenario_runs}
                  </div>
                </div>
                <div className="kv-box">
                  <div className="kv-label">Writer Queue / Drops</div>
                  <div className="kv-value mono">
                    {diagnostics.persistence.queue_depth} / {diagnostics.persistence.dropped_writes}
                  </div>
                </div>
                <div className="kv-box">
                  <div className="kv-label">DB Path</div>
                  <div
                    className="kv-value mono"
                    style={{ fontSize: 11.5, wordBreak: "break-all" }}
                  >
                    {diagnostics.persistence.db_path}
                  </div>
                </div>
              </div>

              {diagnostics.persistence.last_db_error && (
                <div className="alert alert-crimson" style={{ marginBottom: 10 }}>
                  <span className="mono">{diagnostics.persistence.last_db_error}</span>
                </div>
              )}

              <div className="kv-label" style={{ marginBottom: 6 }}>
                Recent Observed Diagnostic Alerts ({diagnostics.recent_alerts.length})
              </div>
              {diagnostics.recent_alerts.length === 0 ? (
                <div className="kv-unavailable">No fault/retry/rejection alerts recorded.</div>
              ) : (
                <div className="timeline-list" style={{ maxHeight: 165 }}>
                  {diagnostics.recent_alerts.slice(0, 12).map((al, i) => (
                    <div
                      key={`${al.timestamp}-${al.event_type}-${i}`}
                      className="timeline-row"
                      style={{ padding: "6px 10px" }}
                    >
                      <div style={{ display: "flex", justifyContent: "space-between", gap: 8 }}>
                        <span className="mono" style={{ fontSize: 12, fontWeight: 600 }}>
                          {al.event_type}
                          {al.order_id ? ` (${al.order_id})` : ""}
                        </span>
                        <span className="mono" style={{ fontSize: 11.5, color: "#84776D" }}>
                          {fmtTs(al.timestamp)}
                        </span>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </>
          )}
        </section>
      </div>
    </div>
  );
}
