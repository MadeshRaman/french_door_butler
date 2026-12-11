import { useMemo, useState } from "react";
import { Clock } from "lucide-react";
import type { ButlerEvent } from "../types";

interface EventTimelineProps {
  events: ButlerEvent[];
}

function classifyEventTone(eventType: string): string {
  if (
    eventType.includes("ERROR") ||
    eventType.includes("FAILED") ||
    eventType.includes("REJECTED") ||
    eventType.includes("EXTERNAL_CANCELED")
  ) {
    return "pill-crimson";
  }
  if (
    eventType.includes("TIMEOUT") ||
    eventType.includes("WAITING") ||
    eventType.includes("RETRY") ||
    eventType.includes("IGNORED") ||
    eventType === "NAV2_NOT_READY"
  ) {
    return "pill-gold";
  }
  if (
    eventType.includes("DELIVERED") ||
    eventType.includes("COMPLETED") ||
    eventType.includes("CONFIRMED") ||
    eventType.includes("RETURNED_HOME") ||
    eventType.includes("UNLOADED")
  ) {
    return "pill-sage";
  }
  return "pill-terracotta";
}

export function EventTimeline({ events }: EventTimelineProps) {
  const [orderFilter, setOrderFilter] = useState("");
  const [expandedIndex, setExpandedIndex] = useState<number | null>(null);

  const reversed = useMemo(() => {
    const q = orderFilter.trim().toLowerCase();
    return [...events]
      .reverse()
      .filter((ev) => {
        if (!q) return true;
        return (
          (ev.order_id ?? "").toLowerCase().includes(q) ||
          ev.event_type.toLowerCase().includes(q) ||
          (ev.target ?? "").toLowerCase().includes(q)
        );
      });
  }, [events, orderFilter]);

  return (
    <section className="card">
      <div className="card-header">
        <div className="card-title-group">
          <Clock size={17} color="#B0893E" />
          <h2 className="card-title">Orchestrator Event Timeline</h2>
          <span className="card-tag">Passive View · Last {events.length}</span>
        </div>
        <input
          className="input mono"
          style={{ maxWidth: 260 }}
          placeholder="Filter order_id / event / target"
          value={orderFilter}
          onChange={(e) => setOrderFilter(e.target.value)}
        />
      </div>

      {reversed.length === 0 ? (
        <div className="kv-unavailable">
          No matching /butler/events messages recorded yet.
        </div>
      ) : (
        <div className="timeline-list">
          {reversed.map((ev, idx) => {
            const ts = new Date(ev.timestamp * 1000).toLocaleTimeString([], {
              hour12: false,
              hour: "2-digit",
              minute: "2-digit",
              second: "2-digit",
            });
            const isOpen = expandedIndex === idx;
            return (
              <div key={`${ev.timestamp}-${ev.event_type}-${idx}`} className="timeline-row">
                <div
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: 8,
                    flexWrap: "wrap",
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <span className="mono" style={{ fontSize: 11.5, color: "#84776D" }}>
                      {ts}
                    </span>
                    <span className={`pill ${classifyEventTone(ev.event_type)} mono`}>
                      {ev.event_type}
                    </span>
                    {ev.order_id && (
                      <span className="mono" style={{ fontSize: 12, color: "#1F1916" }}>
                        order={ev.order_id}
                      </span>
                    )}
                    {ev.target && (
                      <span className="mono" style={{ fontSize: 12, color: "#5C5149" }}>
                        target={ev.target}
                      </span>
                    )}
                  </div>
                  <button
                    type="button"
                    className="btn"
                    style={{ padding: "3px 9px", fontSize: 11 }}
                    onClick={() => setExpandedIndex(isOpen ? null : idx)}
                  >
                    {isOpen ? "Hide JSON" : "JSON"}
                  </button>
                </div>
                {isOpen && (
                  <pre
                    className="mono"
                    style={{
                      marginTop: 8,
                      marginBottom: 0,
                      padding: 10,
                      borderRadius: 6,
                      backgroundColor: "#FAF7F2",
                      border: "1px solid #E4DDD3",
                      fontSize: 11.5,
                      overflowX: "auto",
                    }}
                  >
                    {JSON.stringify(ev, null, 2)}
                  </pre>
                )}
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
