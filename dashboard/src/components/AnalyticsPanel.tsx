import { useMemo } from "react";
import { BarChart3 } from "lucide-react";
import type {
  AuditAnalytics,
  ButlerEvent,
  ButlerStatus,
  OrderAuditRecord,
} from "../types";

interface AnalyticsPanelProps {
  status: ButlerStatus | null;
  events: ButlerEvent[];
  auditAnalytics: AuditAnalytics | null;
  auditOrders: OrderAuditRecord[];
}

interface ObservedOrderDuration {
  orderId: string;
  durationSec: number;
  outcome: string;
}

function fmtSec(val: number | null | undefined): string {
  return typeof val === "number" && Number.isFinite(val) ? `${val.toFixed(2)}s` : "N/A";
}

export function AnalyticsPanel({
  status,
  events,
  auditAnalytics,
  auditOrders,
}: AnalyticsPanelProps) {
  const stats = status?.stats;

  // Compute real delivery durations strictly from paired observed session events or audited orders.
  const observedDurations = useMemo<ObservedOrderDuration[]>(() => {
    if (auditOrders.length > 0) {
      const fromAudit = auditOrders
        .filter((o) => o.phase_durations_sec.total_duration !== null)
        .map((o) => ({
          orderId: o.order_id,
          durationSec: Number((o.phase_durations_sec.total_duration ?? 0).toFixed(2)),
          outcome: o.status,
        }));
      if (fromAudit.length > 0) return fromAudit;
    }

    const startTimes = new Map<string, number>();
    const results: ObservedOrderDuration[] = [];
    for (const ev of events) {
      if (!ev.order_id) continue;
      if (ev.event_type === "ORDER_STARTED" && !startTimes.has(ev.order_id)) {
        startTimes.set(ev.order_id, ev.timestamp);
      } else if (ev.event_type === "ORDER_COMPLETED") {
        const started = startTimes.get(ev.order_id);
        if (started !== undefined && ev.timestamp >= started) {
          const outcome = String(ev.details?.status ?? "completed");
          results.push({
            orderId: ev.order_id,
            durationSec: Number((ev.timestamp - started).toFixed(2)),
            outcome,
          });
        }
      }
    }
    return results;
  }, [auditOrders, events]);

  const maxDuration = Math.max(1, ...observedDurations.map((d) => d.durationSec));
  const dur = auditAnalytics?.durations;
  const retryEntries = auditAnalytics
    ? Object.entries(auditAnalytics.retries.by_target)
    : [];

  return (
    <section className="card">
      <div className="card-header">
        <div className="card-title-group">
          <BarChart3 size={17} color="#3F6E58" />
          <h2 className="card-title">Observed Operational Analytics</h2>
          <span className="card-tag">SQLite Audit + Live Stats</span>
        </div>
      </div>

      {!stats && !auditAnalytics ? (
        <div className="kv-unavailable">
          Analytics unavailable — awaiting /butler/status or SQLite audit records.
        </div>
      ) : (
        <>
          <div className="kv-grid" style={{ marginBottom: 16 }}>
            <div className="kv-box">
              <div className="kv-label">Live Session Orders</div>
              <div className="kv-value mono">
                {stats ? stats.total_orders : auditAnalytics?.order_outcomes.total ?? 0}
              </div>
            </div>
            <div className="kv-box">
              <div className="kv-label">Completed / Partial</div>
              <div className="kv-value mono" style={{ color: "#3F6E58" }}>
                {stats
                  ? `${stats.completed_orders} / ${stats.partially_completed_orders}`
                  : `${auditAnalytics?.order_outcomes.completed ?? 0} / ${auditAnalytics?.order_outcomes.partially_completed ?? 0}`}
              </div>
            </div>
            <div className="kv-box">
              <div className="kv-label">Cancelled / Failed</div>
              <div className="kv-value mono" style={{ color: "#B4322E" }}>
                {stats
                  ? `${stats.cancelled_orders} / ${stats.failed_orders}`
                  : `${auditAnalytics?.order_outcomes.cancelled ?? 0} / ${auditAnalytics?.order_outcomes.failed ?? 0}`}
              </div>
            </div>
            <div className="kv-box">
              <div className="kv-label">Tables Delivered</div>
              <div className="kv-value mono">
                {stats
                  ? stats.tables_delivered
                  : auditAnalytics?.table_outcomes.delivered ?? 0}
              </div>
            </div>
            <div className="kv-box">
              <div className="kv-label">Timeouts / Cancels</div>
              <div className="kv-value mono">
                {stats
                  ? `${stats.tables_timed_out} / ${stats.tables_cancelled}`
                  : `${auditAnalytics?.table_outcomes.timed_out ?? 0} / ${auditAnalytics?.table_outcomes.cancelled ?? 0}`}
              </div>
            </div>
            <div className="kv-box">
              <div className="kv-label">Kitchen Returns</div>
              <div className="kv-value mono">
                {stats
                  ? stats.kitchen_returns
                  : auditAnalytics?.food_recovery.kitchen_returns ?? 0}
              </div>
            </div>
            <div className="kv-box">
              <div className="kv-label">Manually Cleared</div>
              <div className="kv-value mono">
                {stats
                  ? stats.manually_cleared_orders
                  : auditAnalytics?.food_recovery.manually_cleared_orders ?? 0}
              </div>
            </div>
            <div className="kv-box">
              <div className="kv-label">Observed Nav Retries</div>
              <div className="kv-value mono">
                {auditAnalytics ? auditAnalytics.retries.total : "N/A"}
              </div>
            </div>
          </div>

          <div
            style={{
              paddingTop: 12,
              marginBottom: 14,
              borderTop: "1px solid #E4DDD3",
            }}
          >
            <div className="kv-label" style={{ marginBottom: 8 }}>
              Persisted Phase Duration Summary (Avg / Max · Strictly Observed)
            </div>
            <div className="kv-grid">
              <div className="kv-box">
                <div className="kv-label">Total Order (n={dur?.total_order.count ?? 0})</div>
                <div className="kv-value mono">
                  {dur ? `${dur.total_order.avg_display} / ${dur.total_order.max_display}` : "N/A"}
                </div>
              </div>
              <div className="kv-box">
                <div className="kv-label">Kitchen Nav (n={dur?.kitchen_nav.count ?? 0})</div>
                <div className="kv-value mono">
                  {dur ? `${dur.kitchen_nav.avg_display} / ${dur.kitchen_nav.max_display}` : "N/A"}
                </div>
              </div>
              <div className="kv-box">
                <div className="kv-label">Table Nav (n={dur?.table_nav.count ?? 0})</div>
                <div className="kv-value mono">
                  {dur ? `${dur.table_nav.avg_display} / ${dur.table_nav.max_display}` : "N/A"}
                </div>
              </div>
              <div className="kv-box">
                <div className="kv-label">Return Nav (n={dur?.return_nav.count ?? 0})</div>
                <div className="kv-value mono">
                  {dur ? `${dur.return_nav.avg_display} / ${dur.return_nav.max_display}` : "N/A"}
                </div>
              </div>
            </div>

            {retryEntries.length > 0 && (
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginTop: 10 }}>
                {retryEntries.map(([target, count]) => (
                  <span key={target} className="pill pill-gold mono">
                    retry({target}): {count}
                  </span>
                ))}
              </div>
            )}
          </div>

          <div
            style={{
              paddingTop: 12,
              borderTop: "1px solid #E4DDD3",
            }}
          >
            <div className="kv-label" style={{ marginBottom: 8 }}>
              Observed Order Durations (ORDER_STARTED → ORDER_COMPLETED)
            </div>
            {observedDurations.length === 0 ? (
              <div className="kv-unavailable">
                N/A — no completed order durations recorded in SQLite/session buffer yet.
              </div>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                {observedDurations.slice(0, 12).map((item) => {
                  const pct = Math.max(8, (item.durationSec / maxDuration) * 100);
                  const barColor =
                    item.outcome === "completed"
                      ? "#3F6E58"
                      : item.outcome === "partially_completed"
                      ? "#B0893E"
                      : "#C2593F";
                  return (
                    <div
                      key={item.orderId}
                      style={{
                        display: "grid",
                        gridTemplateColumns: "155px 1fr 75px",
                        gap: 10,
                        alignItems: "center",
                      }}
                    >
                      <span className="mono" style={{ fontSize: 12 }}>
                        {item.orderId}
                      </span>
                      <div
                        style={{
                          height: 12,
                          borderRadius: 6,
                          backgroundColor: "#F5EFE6",
                          overflow: "hidden",
                        }}
                      >
                        <div
                          style={{
                            width: `${pct}%`,
                            height: "100%",
                            backgroundColor: barColor,
                          }}
                        />
                      </div>
                      <span className="mono" style={{ fontSize: 12, textAlign: "right" }}>
                        {fmtSec(item.durationSec)}
                      </span>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </>
      )}
    </section>
  );
}
