import { useState } from "react";
import { AlertTriangle, Lock, RotateCcw, ShieldCheck } from "lucide-react";
import type { ButlerStatus, CommandResultFeedback } from "../types";

interface FailureRecoveryCenterProps {
  status: ButlerStatus | null;
  readOnlyLocked: boolean;
  sendCommand: (
    endpoint: "/api/orders/recover",
    payload: Record<string, unknown>
  ) => Promise<CommandResultFeedback>;
}

export function FailureRecoveryCenter({
  status,
  readOnlyLocked,
  sendCommand,
}: FailureRecoveryCenterProps) {
  const [confirmClearModal, setConfirmClearModal] = useState(false);
  const [busy, setBusy] = useState(false);

  const inError = status?.state === "error";
  const hasFood = Boolean(status?.has_food);
  const canReturnKitchen = !readOnlyLocked && !busy && inError && hasFood;
  const canClearFood = !readOnlyLocked && !busy && inError && hasFood;
  const canReset = !readOnlyLocked && !busy && inError && !hasFood;

  const invokeRecover = async (action: "return_kitchen" | "food_cleared" | "reset") => {
    if (readOnlyLocked || busy || !inError) return;
    if ((action === "return_kitchen" || action === "food_cleared") && !hasFood) return;
    if (action === "reset" && hasFood) return;
    setBusy(true);
    await sendCommand("/api/orders/recover", {
      action,
      reason: `dashboard_${action}`,
    });
    setConfirmClearModal(false);
    setBusy(false);
  };

  return (
    <section
      className="card"
      style={
        inError
          ? { borderColor: "#B4322E", boxShadow: "0 0 0 1px rgba(180,50,46,0.18)" }
          : undefined
      }
    >
      <div className="card-header">
        <div className="card-title-group">
          <AlertTriangle size={17} color={inError ? "#B4322E" : "#B0893E"} />
          <h2 className="card-title">Failure &amp; Food Recovery Center</h2>
          <span className="card-tag card-tag-control">Safety-Gated Controls</span>
        </div>
        <span className={`pill ${inError ? "pill-crimson" : "pill-sage"}`}>
          {inError ? "ERROR HOLD ACTIVE" : "No Active Error Hold"}
        </span>
      </div>

      <div className="kv-grid" style={{ marginBottom: 14 }}>
        <div className="kv-box">
          <div className="kv-label">Error Reason</div>
          <div className="kv-value mono">
            {status?.error_reason ? (
              status.error_reason
            ) : (
              <span className="kv-unavailable">None</span>
            )}
          </div>
        </div>
        <div className="kv-box">
          <div className="kv-label">Food Onboard</div>
          <div className="kv-value">
            {status ? (hasFood ? "True (Blocked until reconciled)" : "False (Cleared)") : "Unavailable"}
          </div>
        </div>
        <div className="kv-box">
          <div className="kv-label">Food Recovery Disposition</div>
          <div className="kv-value mono">
            {status?.food_recovery_disposition ??
              status?.last_completed_order?.food_recovery_disposition ?? (
                <span className="kv-unavailable">None</span>
              )}
          </div>
        </div>
      </div>

      {hasFood && inError && (
        <div className="alert alert-crimson" style={{ marginBottom: 12 }}>
          <span>
            Undelivered food remains on board. Queue advancement and{" "}
            <span className="mono">reset</span> are locked until food returns to kitchen or
            an operator confirms physical clearance.
          </span>
        </div>
      )}

      {confirmClearModal && (
        <div className="alert alert-gold" style={{ marginBottom: 12, flexDirection: "column" }}>
          <div>
            <strong>Confirm Physical Food Removal:</strong> Marking{" "}
            <span className="mono">food_cleared</span> records{" "}
            <span className="mono">manually_cleared_orders</span> without incrementing{" "}
            <span className="mono">kitchen_returns</span>. Verify tray is physically empty first.
          </div>
          <div style={{ display: "flex", gap: 8, marginTop: 6 }}>
            <button
              type="button"
              className="btn btn-primary"
              disabled={busy}
              onClick={() => void invokeRecover("food_cleared")}
            >
              Confirm Physical Clearance
            </button>
            <button
              type="button"
              className="btn"
              onClick={() => setConfirmClearModal(false)}
            >
              Abort
            </button>
          </div>
        </div>
      )}

      <div style={{ display: "flex", gap: 10, flexWrap: "wrap", alignItems: "center" }}>
        {readOnlyLocked && (
          <span className="pill pill-gold">
            <Lock size={12} /> Unlock Read-Only to execute recovery
          </span>
        )}
        <button
          type="button"
          className="btn btn-primary"
          disabled={!canReturnKitchen}
          title={
            !inError
              ? "Enabled only when state === 'error' and has_food === true"
              : !hasFood
              ? "No undelivered food on board"
              : "Navigate back to kitchen to unload food"
          }
          onClick={() => void invokeRecover("return_kitchen")}
        >
          <RotateCcw size={14} /> Return Food to Kitchen
        </button>
        <button
          type="button"
          className="btn btn-gold"
          disabled={!canClearFood}
          onClick={() => setConfirmClearModal(true)}
        >
          <ShieldCheck size={14} /> Mark Food Manually Cleared
        </button>
        <button
          type="button"
          className="btn"
          disabled={!canReset}
          title={hasFood ? "Rejected while has_food=true" : "Reset error state"}
          onClick={() => void invokeRecover("reset")}
        >
          Reset to Idle / Advance Queue
        </button>
      </div>
    </section>
  );
}
