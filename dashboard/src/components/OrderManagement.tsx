import { useState } from "react";
import { CheckCircle2, ClipboardList, Lock, Send, XCircle } from "lucide-react";
import type {
  BridgeConfig,
  ButlerEvent,
  ButlerStatus,
  CommandResultFeedback,
} from "../types";

interface OrderManagementProps {
  status: ButlerStatus | null;
  config: BridgeConfig | null;
  events: ButlerEvent[];
  readOnlyLocked: boolean;
  lastCommandFeedback: CommandResultFeedback | null;
  sendCommand: (
    endpoint: "/api/orders/submit" | "/api/orders/confirm" | "/api/orders/cancel",
    payload: Record<string, unknown>
  ) => Promise<CommandResultFeedback>;
}

const TABLE_STATUS_CLASS: Record<string, string> = {
  pending: "pill-muted",
  en_route: "pill-terracotta",
  waiting_confirmation: "pill-gold",
  delivered: "pill-sage",
  timed_out: "pill-crimson",
  cancelled: "pill-crimson",
  skipped: "pill-muted",
};

export function OrderManagement({
  status,
  config,
  events,
  readOnlyLocked,
  lastCommandFeedback,
  sendCommand,
}: OrderManagementProps) {
  const availableTables = config?.tables ?? ["table1", "table2", "table3"];
  const [selectedTables, setSelectedTables] = useState<string[]>(["table1"]);
  const [customOrderId, setCustomOrderId] = useState("");
  const [confirmMode, setConfirmMode] = useState<"default" | "true" | "false">("default");
  const [cancelScope, setCancelScope] = useState<"ORDER" | "TABLE">("TABLE");
  const [cancelTable, setCancelTable] = useState("table2");
  const [cancelReason, setCancelReason] = useState("operator_cancelled");
  const [validationMsg, setValidationMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const toggleTable = (tbl: string) => {
    setValidationMsg(null);
    setSelectedTables((prev) =>
      prev.includes(tbl) ? prev.filter((item) => item !== tbl) : [...prev, tbl]
    );
  };

  const handleSubmitOrder = async () => {
    if (selectedTables.length === 0) {
      setValidationMsg("Select at least one destination table before submitting.");
      return;
    }
    setValidationMsg(null);
    setBusy(true);
    const payload: Record<string, unknown> = { tables: selectedTables };
    if (customOrderId.trim()) payload.order_id = customOrderId.trim();
    if (confirmMode !== "default") {
      payload.require_confirmation = confirmMode === "true";
    }
    await sendCommand("/api/orders/submit", payload);
    setBusy(false);
  };

  const handleConfirm = async (location: string) => {
    setValidationMsg(null);
    setBusy(true);
    const payload: Record<string, unknown> = { location };
    if (status?.current_order_id) payload.order_id = status.current_order_id;
    await sendCommand("/api/orders/confirm", payload);
    setBusy(false);
  };

  const handleCancel = async () => {
    setValidationMsg(null);
    if (cancelScope === "TABLE" && !cancelTable) {
      setValidationMsg("Select a table ID for TABLE cancellation.");
      return;
    }
    setBusy(true);
    const payload: Record<string, unknown> = {
      scope: cancelScope,
      reason: cancelReason.trim() || "operator_cancelled",
    };
    if (cancelScope === "TABLE") payload.table_id = cancelTable;
    if (status?.current_order_id) payload.order_id = status.current_order_id;
    await sendCommand("/api/orders/cancel", payload);
    setBusy(false);
  };

  const latestBackendOrderEvent = [...events]
    .reverse()
    .find((ev) =>
      [
        "ORDER_SUBMITTED",
        "ORDER_REJECTED",
        "CONFIRM_IGNORED",
        "CONFIRM_REJECTED",
        "KITCHEN_PICKUP_CONFIRMED",
        "TABLE_DELIVERED",
        "CANCEL_REJECTED",
        "CANCEL_IGNORED",
        "TABLE_CANCELLED",
        "ORDER_CANCELLED",
      ].includes(ev.event_type)
    );

  const waitingKitchen = status?.state === "waiting_kitchen_confirmation";
  const waitingTable = status?.state === "waiting_table_confirmation";

  return (
    <div className="grid-2">
      {/* PASSIVE ORDER & QUEUE VISIBILITY */}
      <section className="card">
        <div className="card-header">
          <div className="card-title-group">
            <ClipboardList size={17} color="#B0893E" />
            <h2 className="card-title">Active Order &amp; Queue State</h2>
            <span className="card-tag">Passive View</span>
          </div>
          <span className="pill pill-muted mono">
            Pending Queue: {status ? status.pending_orders_count : "?"}
          </span>
        </div>

        <div className="kv-grid" style={{ marginBottom: 14 }}>
          <div className="kv-box">
            <div className="kv-label">Current Order ID</div>
            <div className="kv-value mono">
              {status?.current_order_id ?? (
                <span className="kv-unavailable">None (Idle)</span>
              )}
            </div>
          </div>
          <div className="kv-box">
            <div className="kv-label">Order Status</div>
            <div className="kv-value mono">
              {status?.current_order_status ?? (
                <span className="kv-unavailable">None</span>
              )}
            </div>
          </div>
          <div className="kv-box">
            <div className="kv-label">Confirmation State</div>
            <div className="kv-value">
              {waitingKitchen ? (
                <span className="pill pill-gold">
                  Awaiting Kitchen ({config?.kitchen_timeout_sec ?? 15}s timeout)
                </span>
              ) : waitingTable ? (
                <span className="pill pill-gold">
                  Awaiting {status?.current_target} ({config?.table_timeout_sec ?? 15}s timeout)
                </span>
              ) : (
                <span className="pill pill-muted">No active confirmation hold</span>
              )}
            </div>
          </div>
        </div>

        <div style={{ marginBottom: 14 }}>
          <div className="kv-label" style={{ marginBottom: 8 }}>
            Per-Table Stop Progress
          </div>
          {status && Object.keys(status.table_statuses).length > 0 ? (
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              {Object.entries(status.table_statuses).map(([tbl, st]) => (
                <span
                  key={tbl}
                  className={`pill ${TABLE_STATUS_CLASS[st] ?? "pill-muted"} mono`}
                >
                  {tbl}: {st}
                </span>
              ))}
            </div>
          ) : (
            <div className="kv-unavailable">No active table stops</div>
          )}
        </div>

        <div
          style={{
            paddingTop: 10,
            borderTop: "1px solid #E4DDD3",
            fontSize: 12.5,
            color: "#5C5149",
          }}
        >
          <strong>Last Completed Order:</strong>{" "}
          {status?.last_completed_order ? (
            <span className="mono">
              {status.last_completed_order.order_id} [{status.last_completed_order.status}] ·
              delivered=[{status.last_completed_order.delivered_tables.join(", ")}] · return=
              {status.last_completed_order.return_destination ?? "none"}
            </span>
          ) : (
            <span className="kv-unavailable">None recorded in current session</span>
          )}
        </div>
      </section>

      {/* SEPARATED COMMAND CONTROLS */}
      <section className="card card-linen">
        <div className="card-header">
          <div className="card-title-group">
            <Send size={16} color="#C2593F" />
            <h2 className="card-title">Operator Command Console</h2>
            <span className="card-tag card-tag-control">Mutates Robot State</span>
          </div>
          {readOnlyLocked && (
            <span className="pill pill-gold">
              <Lock size={12} /> Read-Only Locked
            </span>
          )}
        </div>

        {validationMsg && (
          <div className="alert alert-crimson" style={{ marginBottom: 12 }}>
            <span>{validationMsg}</span>
          </div>
        )}

        {lastCommandFeedback && (
          <div
            className={`alert ${lastCommandFeedback.ok ? "alert-sage" : "alert-crimson"}`}
            style={{ marginBottom: 12 }}
          >
            <span className="mono">{lastCommandFeedback.message}</span>
          </div>
        )}

        {latestBackendOrderEvent && (
          <div
            className={`alert ${
              latestBackendOrderEvent.event_type.includes("REJECTED") ||
              latestBackendOrderEvent.event_type.includes("IGNORED")
                ? "alert-gold"
                : "alert-sage"
            }`}
            style={{ marginBottom: 12 }}
          >
            <span>
              <strong>Orchestrator Reply:</strong>{" "}
              <span className="mono">{latestBackendOrderEvent.event_type}</span>
              {latestBackendOrderEvent.target ? ` (${latestBackendOrderEvent.target})` : ""}
            </span>
          </div>
        )}

        {/* Submit Order */}
        <div style={{ marginBottom: 14 }}>
          <div className="kv-label" style={{ marginBottom: 6 }}>
            1. Dispatch Order (/butler/orders/submit)
          </div>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 8 }}>
            {availableTables.map((tbl) => {
              const checked = selectedTables.includes(tbl);
              return (
                <button
                  key={tbl}
                  type="button"
                  disabled={readOnlyLocked}
                  onClick={() => toggleTable(tbl)}
                  className={`btn ${checked ? "btn-primary" : ""}`}
                  style={{ padding: "6px 12px" }}
                >
                  {tbl}
                </button>
              );
            })}
          </div>
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8, marginBottom: 8 }}>
            <input
              className="input mono"
              placeholder="Optional order_id"
              value={customOrderId}
              disabled={readOnlyLocked}
              onChange={(e) => setCustomOrderId(e.target.value)}
            />
            <select
              className="select"
              value={confirmMode}
              disabled={readOnlyLocked}
              onChange={(e) => setConfirmMode(e.target.value as "default" | "true" | "false")}
            >
              <option value="default">Confirm Policy: Node Default</option>
              <option value="true">Require Confirmation: True</option>
              <option value="false">Auto-Confirm (Scenario 1): False</option>
            </select>
          </div>
          <button
            type="button"
            className="btn btn-primary"
            disabled={readOnlyLocked || busy}
            onClick={() => void handleSubmitOrder()}
            style={{ width: "100%" }}
          >
            <Send size={14} /> Submit Delivery Order ({selectedTables.join(", ") || "none"})
          </button>
        </div>

        {/* Confirm Controls */}
        <div
          style={{
            marginBottom: 14,
            paddingTop: 12,
            borderTop: "1px solid #E4DDD3",
          }}
        >
          <div className="kv-label" style={{ marginBottom: 6 }}>
            2. Handshake Confirmation (/butler/orders/confirm)
          </div>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <button
              type="button"
              className="btn btn-sage"
              disabled={readOnlyLocked || busy || !waitingKitchen}
              onClick={() => void handleConfirm("kitchen")}
            >
              <CheckCircle2 size={14} /> Confirm Kitchen Pickup
            </button>
            <button
              type="button"
              className="btn btn-gold"
              disabled={readOnlyLocked || busy || !waitingTable || !status?.current_target}
              onClick={() =>
                status?.current_target && void handleConfirm(status.current_target)
              }
            >
              <CheckCircle2 size={14} /> Confirm Table{" "}
              {waitingTable && status?.current_target ? `(${status.current_target})` : ""}
            </button>
          </div>
        </div>

        {/* Cancel Controls */}
        <div
          style={{
            paddingTop: 12,
            borderTop: "1px solid #E4DDD3",
          }}
        >
          <div className="kv-label" style={{ marginBottom: 6 }}>
            3. Cancellation Control (/butler/orders/cancel)
          </div>
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8, marginBottom: 8 }}>
            <select
              className="select"
              value={cancelScope}
              disabled={readOnlyLocked}
              onChange={(e) => setCancelScope(e.target.value as "ORDER" | "TABLE")}
            >
              <option value="TABLE">Scope: Single TABLE</option>
              <option value="ORDER">Scope: Entire ORDER</option>
            </select>
            {cancelScope === "TABLE" ? (
              <select
                className="select"
                value={cancelTable}
                disabled={readOnlyLocked}
                onChange={(e) => setCancelTable(e.target.value)}
              >
                {availableTables.map((t) => (
                  <option key={t} value={t}>
                    {t}
                  </option>
                ))}
              </select>
            ) : (
              <input
                className="input"
                value={cancelReason}
                disabled={readOnlyLocked}
                onChange={(e) => setCancelReason(e.target.value)}
                placeholder="Reason"
              />
            )}
          </div>
          <button
            type="button"
            className="btn btn-crimson"
            disabled={readOnlyLocked || busy}
            onClick={() => void handleCancel()}
            style={{ width: "100%" }}
          >
            <XCircle size={14} /> Send Cancel (
            {cancelScope === "TABLE" ? `TABLE:${cancelTable}` : "ORDER"})
          </button>
        </div>
      </section>
    </div>
  );
}
