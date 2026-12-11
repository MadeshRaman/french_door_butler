import { Activity } from "lucide-react";
import type { BridgeHealth, ButlerStatus, RobotPose } from "../types";

interface RobotTelemetryProps {
  status: ButlerStatus | null;
  pose: RobotPose | null;
  health: BridgeHealth | null;
  wsConnected: boolean;
}

export function RobotTelemetry({
  status,
  pose,
  health,
  wsConnected,
}: RobotTelemetryProps) {
  const formatState = (state: string | undefined): string => {
    if (!state) return "Unavailable";
    return state.replace(/_/g, " ").toUpperCase();
  };

  const statePillClass = (state: string | undefined): string => {
    if (!state) return "pill-muted";
    if (state === "error") return "pill-crimson";
    if (state === "idle") return "pill-sage";
    if (state.startsWith("waiting_")) return "pill-gold";
    return "pill-terracotta";
  };

  return (
    <section className="card">
      <div className="card-header">
        <div className="card-title-group">
          <Activity size={17} color="#3F6E58" />
          <h2 className="card-title">Robot Telemetry &amp; Link State</h2>
          <span className="card-tag">Passive View</span>
        </div>
        <span className={`pill ${statePillClass(status?.state)}`}>
          <span className="dot" />
          {formatState(status?.state)}
        </span>
      </div>

      <div className="kv-grid">
        <div className="kv-box">
          <div className="kv-label">Active Target</div>
          <div className="kv-value mono">
            {status?.current_target ? (
              status.current_target
            ) : (
              <span className="kv-unavailable">None (Idle)</span>
            )}
          </div>
        </div>

        <div className="kv-box">
          <div className="kv-label">Distance Remaining</div>
          <div className="kv-value mono">
            {typeof status?.distance_remaining_m === "number" ? (
              `${status.distance_remaining_m.toFixed(2)} m`
            ) : (
              <span className="kv-unavailable">Not exposed while idle</span>
            )}
          </div>
        </div>

        <div className="kv-box">
          <div className="kv-label">Live AMCL Pose</div>
          <div className="kv-value mono">
            {pose ? (
              `x=${pose.x.toFixed(2)} y=${pose.y.toFixed(2)} θ=${pose.yaw.toFixed(2)}`
            ) : (
              <span className="kv-unavailable">Unavailable (/amcl_pose)</span>
            )}
          </div>
        </div>

        <div className="kv-box">
          <div className="kv-label">Food Onboard</div>
          <div className="kv-value">
            {status ? (
              <span className={`pill ${status.has_food ? "pill-terracotta" : "pill-sage"}`}>
                {status.has_food ? "YES — Undelivered Food" : "NO — Clear"}
              </span>
            ) : (
              <span className="kv-unavailable">Unavailable</span>
            )}
          </div>
        </div>

        <div className="kv-box">
          <div className="kv-label">ROS / WebSocket Heartbeat</div>
          <div className="kv-value mono" style={{ fontSize: 12.5 }}>
            {wsConnected && health?.orchestrator_connected ? (
              <span style={{ color: "#3F6E58" }}>
                Connected ({health.last_status_age_sec?.toFixed(1) ?? "0.0"}s ago)
              </span>
            ) : (
              <span className="kv-unavailable">
                WS:{wsConnected ? "ON" : "OFF"} · ROS:{health?.ros_connected ? "ON" : "OFF"} · Orch:
                {health?.orchestrator_connected ? "ON" : "Unavailable"}
              </span>
            )}
          </div>
        </div>

        <div className="kv-box">
          <div className="kv-label">Generation Counters</div>
          <div className="kv-value mono">
            {status ? (
              `nav=${status.goal_generation_id} · tmr=${status.timer_generation_id}`
            ) : (
              <span className="kv-unavailable">Unavailable</span>
            )}
          </div>
        </div>

        <div className="kv-box">
          <div className="kv-label">Confirm Policy</div>
          <div className="kv-value">
            {status ? (
              status.require_confirmation ? "Required" : "Auto-Confirm (Direct)"
            ) : (
              <span className="kv-unavailable">Unavailable</span>
            )}
          </div>
        </div>

        <div className="kv-box">
          <div className="kv-label">Queued Orders</div>
          <div className="kv-value mono">
            {status ? status.pending_orders_count : <span className="kv-unavailable">Unavailable</span>}
          </div>
        </div>
      </div>

      <div
        style={{
          marginTop: 14,
          paddingTop: 10,
          borderTop: "1px solid #E4DDD3",
          fontSize: 12,
          color: "#5C5149",
          display: "flex",
          justifyContent: "space-between",
          flexWrap: "wrap",
          gap: 10,
        }}
      >
        <span>
          <strong>Battery / Motor Currents / Tray Load:</strong>{" "}
          <span className="kv-unavailable">Not exposed by current interface</span>
        </span>
        <span className="mono">
          Pose Cov XY:{" "}
          {pose ? pose.covariance_xy.toFixed(4) : "Unavailable"}
        </span>
      </div>
    </section>
  );
}
